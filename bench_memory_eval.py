"""
Memory retrieval evaluation harness.

Answers one question with numbers instead of opinion: for a corpus the size
Aeve actually has, does the dense+cross-encoder stack retrieve better than
plain FTS5, and is the LLM selector's job even reachable?

Costs ZERO API calls. The embedder and cross-encoder are local models (CPU);
the only stage that would call a provider is the stage-3 selector, which is
stubbed here — and stubbing it is the point: stage 3 can only choose from what
stage 1 recalled, so RECALL@k is the ceiling on the whole system's accuracy.
If the right memory is not in the candidate pool, no selector, however smart,
can return it.

Corpus: synthetic but realistic — content-first summaries in the shape
memory/summarizer.py now writes, with deliberate DISTRACTORS (near-neighbours
on the same topic), because retrieval only fails where things look alike.

Queries come in three flavours, and the split is the experiment:

  precise    names the thing ("fix CRLF handling in patch_tool")
  vibecoder  sloppy, underspecified ("that line ending thing")
  paraphrase semantic, near-zero lexical overlap with the memory

`paraphrase` is the decisive category. Lexical search should lose there and
embeddings should win — that is the entire argument for carrying 180MB of
models. If dense retrieval does NOT beat FTS5 on paraphrase queries at this
corpus size, the vector stack is not earning its dependencies.

Usage:
    python bench_memory_eval.py            # all runners that are installed
    python bench_memory_eval.py --n 400    # bigger synthetic corpus

KNOWN LIMITATIONS — read before trusting a number to justify a tuning change:

* Retrieval DEPTH here is max(ks)=20; production calls get_context(top_k=5),
  which propagates a smaller k into dense_k, FTS depth, pool depth, the decide()
  slice and the stage-3 pool. "recall@20 = 100%" was measured at dense_k=160 and
  does NOT transfer to the top_k=5 production path — and this harness exercises
  search()/the runners, not get_context(), so the shipped path (and
  exclude_conversation_id, which production always passes) is not directly
  measured. Re-run at production depth before tuning RRF k / pool depth / margin
  / recency_weight. (item 22)
* The `paraphrase` set does NOT have the near-zero lexical overlap its name
  claims — measured mean overlap ~29% against the corpus, so FTS/grep score well
  on it. `vibecoder` (sloppy, ~38% overlap, several zero-overlap) is the
  genuinely hard, decisive category. (item 23)
* 35 queries over 15 unique targets, one fixed seed, no confidence intervals:
  one query ≈ 2.9pp overall / ~7-10pp per category. Any change worth less than
  ~3 queries is below the noise floor here — raise the target count before
  reading small deltas as signal. (item 25)
* `grep_only` is the substring baseline for "does anything beyond grep earn its
  complexity" (item 24).
"""
from __future__ import annotations

import argparse
import os
import random
import sqlite3
import sys
import tempfile
import time
from typing import Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# The stores log at DEBUG per query, which buries the results table.
import logging
logging.disable(logging.INFO)

# --------------------------------------------------------------------------- #
# Zero-API guard.
#
# This benchmark advertises that it costs nothing to run, and that promise
# should be structural rather than a matter of care. MemoryPipeline.search now
# defaults to the SELECTOR path, which calls a real provider with the user's
# configured key — so a benchmark that constructs a pipeline can quietly bill
# 35 queries per runner to whoever runs it.
#
# Replacing acompletion with a raising stub makes any accidental model call
# fail instead of spend. It also makes the `shipped_1+2` runner honest: the
# shipped stage-3 selector catches its own exceptions and falls back to the
# cross-encoder ranking, which is exactly the stages-1-and-2 behaviour that
# runner claims to measure.
# --------------------------------------------------------------------------- #
try:
    import litellm as _litellm

    async def _no_api(*a, **kw):
        raise RuntimeError(
            "bench_memory_eval refuses to call a real model — this harness is "
            "offline by design; stage 3 is meant to be stubbed here.")

    _litellm.acompletion = _no_api
except Exception:                      # litellm absent: nothing to guard
    pass


class _EscalationCounter(logging.Filter):
    """
    Counts the stage-3 escalations, and swallows the log line.

    `_llm_select` catches its own exceptions and logs a WARNING, so the guard
    above produced one identical line per escalating query — dozens of them,
    burying the results table. The count is the part worth keeping: it is
    exactly how often stage 2 declined to decide and handed the question on.
    """
    def __init__(self):
        super().__init__()
        self.n = 0

    def filter(self, record):
        if "selector failed" in record.getMessage():
            self.n += 1
            return False
        return True


ESCALATIONS = _EscalationCounter()
logging.getLogger("memory.pipeline").addFilter(ESCALATIONS)

PROJECT = "proj-eval"
SEED = 20260817


# --------------------------------------------------------------------------- #
# Corpus
#
# Each TARGET is a memory an eval query must retrieve. Each carries its own
# distractors: same topic, same vocabulary, different specifics. A retriever
# that returns "something about line endings" instead of "the CRLF fix in
# patch_tool" has failed, and only distractors expose that.
# --------------------------------------------------------------------------- #

#: (key, summary, tags, raw_content)
TARGETS: List[Tuple[str, str, str, str]] = [
    ("crlf",
     "Fixed CRLF being converted to LF across the whole file in patch_tool's "
     "exact-match path; the replacement now re-joins with the file's original "
     "line ending instead of the normalised one.",
     "patch_tool crlf line-endings windows bugfix",
     "The exact-after-normalisation branch wrote new_content = content_norm."
     "replace(...), which is the LF-normalised copy of the entire file. On a "
     "CRLF repo the first successful edit rewrote every line ending, producing "
     "a diff touching every line. The fuzzy path already re-joined with the "
     "detected ending; the exact path did not. Detected the dominant ending "
     "once, then rebuilt the output with it."),

    ("shell_brace",
     "Closed the shell grouping bypass where a leading brace or if/for keyword "
     "became the classified command, so `{ sudo rm -rf /; }` was judged on `{` "
     "and allowed to run.",
     "security classify_command shell bypass sudo critical",
     "classify_command judged each segment on basename(argv[0]). Shell reserved "
     "words are not commands and were in no table, so a segment starting with "
     "one had its real payload treated as arguments. Because the semicolon set "
     "needs_shell, the line still reached a real shell. Fix: strip leading "
     "keywords and grouping tokens in _head, re-anchor on the next real token, "
     "and escalate an unrecognised head to CONFIRM instead of falling through."),

    ("bash_exit",
     "Repaired bash failure detection: the exit code was parsed with a string "
     "replace that choked on the duration suffix, so every exit code read as "
     "success and the error-streak abort never fired.",
     "orchestrator bash exit-code error-streak react-loop",
     "ShellResult.render emits 'Exit Code: 1  (0.3s)'. The parser did "
     "int(line.replace('Exit Code: ','').strip()) which raised ValueError on "
     "the trailing duration and was swallowed, returning False. pytest exiting "
     "1 and a missing binary exiting 127 both scored as success. Replaced with "
     "a regex anchored at the start of the line."),

    ("faiss_lock",
     "Took the index lock around every FAISS read, not just the rebuild, after "
     "the startup warm thread was found racing the first query's search.",
     "memory faiss threading lock warm race",
     "_index_lock was acquired only inside _ensure_index. search, add_vectors "
     "and remove ran unlocked. warm() rebuilds on a daemon thread and "
     "index_data assigns self.index then calls add_with_ids as two steps, so "
     "the first user turn could search a half-populated index or segfault on "
     "the C++ object."),

    ("wal",
     "Enabled WAL journal mode and a busy timeout on the memory database after "
     "concurrent panel reads during a task threw immediate lock errors that "
     "were swallowed into empty context.",
     "sqlite wal busy-timeout concurrency database-locked",
     "SQLiteStore, ConversationStore and the server's own endpoints each open "
     "separate connections to the same file, and the read endpoints are not "
     "behind the single-task gate. With the default rollback journal and no "
     "busy timeout, opening the memory panel during an INSERT raised SQLITE_BUSY "
     "at once. get_context caught it and returned empty string, so the agent "
     "silently lost memory for that turn."),

    ("workspace",
     "Bound the task workspace to the selected project's directory; it had been "
     "falling back to the server's working directory, so edits landed in the "
     "install folder rather than the user's project.",
     "workspace project-binding set_workspace contextvar",
     "run_task passed project_id for memory scoping only. set_workspace then "
     "fell back to os.getcwd(), which is wherever the server was launched. "
     "Generated files appeared inside the Aeve source tree and the prompt "
     "announced a directory the tools never touched."),

    ("drift",
     "Removed the double-counted growth term in the batch window calculation "
     "that let an edit window leak into the following batch and rewrite code "
     "the model never scoped.",
     "line_journal batch drift edit-window corruption",
     "batch_to_current_slice computed end as stable_end plus drift_before, "
     "which already includes inside-window growth, then added the inner sum a "
     "second time. After an edit adding k lines inside batch 3, re-slicing "
     "returned a window covering the first k lines of batch 4. A SEARCH block "
     "occurring only in the leaked region was edited with full confidence."),

    ("token",
     "Stopped serving the API token from the unauthenticated index page, which "
     "let any co-resident local process read it and drive the shell-capable API.",
     "security auth token localhost loopback rce",
     "PUBLIC_PATHS contained the root path and root() injected window.AEVE_TOKEN "
     "into the HTML. The comment above it rejected a token endpoint because any "
     "process on the machine could call it, then served the token from a page "
     "reachable by exactly those processes. curl plus grep was enough."),

    ("approval",
     "Made a typed 'yes' count as approval for risky edits; the comparison "
     "tested the canonicalised answer against the literal option text, so the "
     "obvious human reply was read as a rejection.",
     "clarify askgate approval confirmation ux",
     "edit_needs_confirmation raises an APPROVAL question with proceed_option "
     "'Apply it'. parse_answer canonicalises yes to 'yes', then approval was "
     "answer.lower() == proceed_option.lower(), which is 'yes' == 'apply it'. "
     "The edit was blocked and the model told the user had declined. Only the "
     "numeric 1 or the exact literal worked."),

    ("steps",
     "Gave the execution phase its own step budget; it shared the research "
     "budget's cap of twenty and silently timed out on multi-file tasks.",
     "budget max_steps execution react-loop timeout",
     "core built one RunBudget(max_steps=20) and assigned it to both "
     "orchestrators. Execution did max_steps = budget.max_steps or 50, which "
     "resolved to 20, so the or-fallback and the comment about execution taking "
     "longer were both dead, and execution got fewer steps than research."),

    ("triage_depth",
     "Added a depth axis to triage so self-contained tasks skip the research "
     "loop and the trade-off matrix, which were costing about ninety seconds on "
     "greenfield work with nothing to research.",
     "triage depth direct deliberate latency speed",
     "Every task ran research then trade-off then execution. For 'write tetris "
     "in cpp' there was no existing code to read and no design to weigh. "
     "Heuristics declare direct only on clear greenfield or small-fix signals "
     "and deliberate on architecture verbs; ambiguity costs one router call."),

    ("redact",
     "Moved redaction ahead of the UI stream writer so secrets in tool output "
     "stop being written to the on-disk event log in cleartext.",
     "security redact secrets logging ui_stream",
     "execute_tool redacted only the returned value. The line above it logged "
     "the raw result to ui_stream.jsonl and the args were logged raw as well, "
     "so a key printed by a command was persisted before redaction ever ran. "
     "The docstring claiming every result passes through redact was false for "
     "the on-disk stream."),

    ("summary_shape",
     "Rewrote stored memory summaries to describe what was done rather than "
     "restating the request, after every row sharing a 'Task:' prefix flattened "
     "the similarity range.",
     "memory summarizer corpus embeddings centroid retrieval",
     "The record was f'Task: {task} | Decision: {d}' with tags scraped from the "
     "task's own words, making the corpus a pile of past questions. The shared "
     "prefix pulled every embedding toward one centroid and 'Task' was the most "
     "common term in both the corpus and the queries."),

    ("import_resolver",
     "Built the generic import resolver: suffix-match the module string against "
     "indexed paths, then verify with the graph that the file actually defines "
     "the imported name.",
     "aeve_graph resolve imports cross-file generic",
     "No per-language resolver code. The module string is matched by trailing "
     "path segment against every indexed path, and the candidate is confirmed "
     "only if the graph shows that file containing the imported symbol. "
     "Measured 113 of 117 correct on flask with zero wrong resolutions, and it "
     "generalises unchanged to go, java, rust and typescript."),

    ("cache_breaks",
     "Stripped stale cache_control markers before re-placing them, because the "
     "rolling breakpoint accumulated one per turn and blew past the provider's "
     "limit of four.",
     "cache_manager prompt-caching anthropic breakpoints",
     "configure_messages_for_caching deep-copied the anchor, marked it, and "
     "returned a list the orchestrator wrote back into live history. Next turn "
     "the anchor moved and a new mark was added while the old one persisted. "
     "The placed counter was recomputed from zero so the guard never fired, and "
     "eight turns produced nine blocks. The provider rejected the request and "
     "the orchestrator swallowed the error, so it looked like research just "
     "stopping after six steps."),
]

#: Distractor families — same vocabulary as a target, different specifics.
DISTRACTORS: List[Tuple[str, str, str]] = [
    ("Normalised line endings when reading files for the context bundler so "
     "batch labels stay stable on Windows checkouts.",
     "line-endings crlf context_bundler windows",
     "Reading a CRLF file and splitting on newline left carriage returns on "
     "every line, which changed the batch label hashes between platforms."),
    ("Documented the shell profile selection order preferring Git Bash then WSL "
     "then PowerShell so commands behave the same across machines.",
     "shell git-bash wsl powershell portability",
     "Nothing runs Linux commands on Windows; it runs them in a Linux "
     "environment. Preference order picks the cheapest available POSIX shell."),
    ("Added exit codes that mean an answer rather than a malfunction, so grep "
     "returning nothing stops counting against the error streak.",
     "orchestrator exit-code grep error-streak",
     "grep and findstr exit 1 for no match, test and diff exit 1 for false, "
     "which exits 1 for not installed. Each is a question answered no."),
    ("Persisted the FAISS index to disk with a two-tempfile replace and a model "
     "name guard so a restart does not re-encode the whole history.",
     "faiss persistence save load atomic",
     "The index was rebuilt on the first query of every process. Save writes "
     "index and ids to temp files then replaces, and load validates the model "
     "name and that ntotal matches the id count."),
    ("Scoped memory retrieval to the active project and excluded the current "
     "conversation, whose turns are already in working memory verbatim.",
     "memory scoping project conversation retrieval",
     "Work from one project surfaced while the user was in another, and "
     "recalling a distilled copy of the current chat paid twice for a worse "
     "version of what history already held."),
    ("Replaced the process-global workspace with a ContextVar so two concurrent "
     "requests in different projects stop overwriting each other's root.",
     "workspace contextvar concurrency isolation",
     "os.chdir was process-global. FastAPI runs each request in its own asyncio "
     "task and each task gets an independent copy of the ContextVar."),
    ("Refused an edit when the SEARCH block matches more than one place in the "
     "scoped window instead of silently taking the first hit.",
     "line_journal ambiguity guard edit safety",
     "Aider edits the wrong function about forty percent of the time when the "
     "anchor is ambiguous. Refusing is the whole differentiator."),
    ("Rotated the local API token on startup and stored it with owner-only "
     "permissions, compared in constant time.",
     "security token permissions hmac startup",
     "token_urlsafe(32) written 0600, compared with compare_digest, and read "
     "from a header rather than a query string so it stays out of logs."),
    ("Added a confirmation prompt before deleting a path, matching the gate "
     "used for dangerous shell commands.",
     "delete_path approval confirmation destructive",
     "delete_path is destructive and needs the same human gate as a dangerous "
     "command; with no approval channel it refuses rather than proceeding."),
    ("Raised the execution phase idle nudge limit and made it accept the last "
     "message after three attempts instead of burning the step budget.",
     "output_orchestrator idle nudge completion-marker",
     "A model that considered itself finished but would not emit the marker "
     "burned every remaining step at full context."),
    ("Cut the architectural wisdom block from the default prompt path where it "
     "rode on every call for no behavioural change.",
     "prompts tokens architectural overhead",
     "Five hundred tokens of book summaries prepended to the call deciding "
     "whether to list a directory."),
    ("Indexed raw_content in the FTS table alongside the summary, because a "
     "one-line summary carries almost no keyword signal.",
     "fts5 sqlite indexing raw_content recall",
     "Stage 1 recall was poor no matter how good the fusion was, because the "
     "sparse side could only match against a single summary line."),
]

FILLER_TEMPLATES = [
    ("Adjusted {mod} so {thing} is handled before {other}.",
     "{mod} refactor cleanup"),
    ("Added a regression test covering {thing} in {mod}.",
     "{mod} tests regression"),
    ("Renamed {thing} in {mod} for consistency with the rest of the package.",
     "{mod} naming cleanup"),
    ("Removed dead code around {thing} in {mod} that no caller reached.",
     "{mod} dead-code cleanup"),
    ("Tightened error handling for {thing} in {mod} so failures surface.",
     "{mod} error-handling robustness"),
]
FILLER_MODS = ["tool_schema", "budget", "mcp_client", "prompt_engine", "runlog",
               "ui_stream", "skeleton", "markers", "store", "extract",
               "directives", "conversation", "reranker", "vector_search",
               "triage", "clarify", "model_router", "lsp_client"]
FILLER_THINGS = ["the retry path", "the timeout", "the cache key", "the parser",
                 "the iterator", "the config lookup", "the pool", "the encoder",
                 "the id mapping", "the fallback", "the validator", "the queue"]


# --------------------------------------------------------------------------- #
# Eval queries
# --------------------------------------------------------------------------- #

PRECISE = "precise"
VIBECODER = "vibecoder"
PARAPHRASE = "paraphrase"

#: (query, target_key, flavour)
QUERIES: List[Tuple[str, str, str]] = [
    # precise — names the artefact
    ("fix CRLF handling in patch_tool", "crlf", PRECISE),
    ("the shell grouping bypass in classify_command", "shell_brace", PRECISE),
    ("bash exit code parsing error streak", "bash_exit", PRECISE),
    ("faiss index lock warm thread race", "faiss_lock", PRECISE),
    ("sqlite WAL busy timeout memory database", "wal", PRECISE),
    ("set_workspace project binding fallback", "workspace", PRECISE),
    ("batch drift double counting line_journal", "drift", PRECISE),
    ("API token served on the index page", "token", PRECISE),
    ("approval yes not matching proceed_option", "approval", PRECISE),
    ("execution phase max_steps budget cap", "steps", PRECISE),

    # vibecoder — sloppy, underspecified, how the actual user types
    ("that line ending thing", "crlf", VIBECODER),
    ("the rm -rf bug u found", "shell_brace", VIBECODER),
    ("why doesnt it notice when tests fail", "bash_exit", VIBECODER),
    ("memory crashes sometimes on startup", "faiss_lock", VIBECODER),
    ("database is locked error", "wal", VIBECODER),
    ("files going to wrong folder", "workspace", VIBECODER),
    ("edits going to the wrong place", "drift", VIBECODER),
    ("the token security thing", "token", VIBECODER),
    ("saying yes doesnt work", "approval", VIBECODER),
    ("it stops before finishing the task", "steps", VIBECODER),

    # paraphrase — semantic, minimal lexical overlap with the stored text
    ("carriage returns got rewritten across an entire source file", "crlf", PARAPHRASE),
    ("a command wrapped in braces escaped the safety policy", "shell_brace", PARAPHRASE),
    ("failing build commands were treated as successful", "bash_exit", PARAPHRASE),
    ("concurrent access to the similarity index corrupted results", "faiss_lock", PARAPHRASE),
    ("two connections to the same store collided under load", "wal", PARAPHRASE),
    ("the agent operated on its own source tree by mistake", "workspace", PARAPHRASE),
    ("a modification landed outside the region it was scoped to", "drift", PARAPHRASE),
    ("credentials were reachable without authenticating first", "token", PARAPHRASE),
    ("confirming a risky action was interpreted as refusal", "approval", PARAPHRASE),
    ("the agent gave up early on work spanning many files", "steps", PARAPHRASE),
    ("we made simple jobs skip the planning stages to save time", "triage_depth", PARAPHRASE),
    ("sensitive values leaked into the event log on disk", "redact", PARAPHRASE),
    ("stored recollections described questions instead of outcomes", "summary_shape", PARAPHRASE),
    ("figuring out which file an import points at without per-language rules",
     "import_resolver", PARAPHRASE),
    ("too many caching markers piled up and the provider rejected the request",
     "cache_breaks", PARAPHRASE),
]


def build_corpus(n_filler: int = 80) -> Tuple[List[dict], Dict[str, int]]:
    """Returns (rows, key -> entry_id). Deterministic."""
    rng = random.Random(SEED)
    rows: List[dict] = []
    key_to_id: Dict[str, int] = {}
    now = time.time()

    items: List[Tuple[Optional[str], str, str, str]] = []
    for key, summary, tags, raw in TARGETS:
        items.append((key, summary, tags, raw))
    for summary, tags, raw in DISTRACTORS:
        items.append((None, summary, tags, raw))
    for i in range(n_filler):
        tpl, tagtpl = FILLER_TEMPLATES[i % len(FILLER_TEMPLATES)]
        mod = FILLER_MODS[(i * 7) % len(FILLER_MODS)]
        thing = FILLER_THINGS[(i * 5) % len(FILLER_THINGS)]
        other = FILLER_THINGS[(i * 3 + 1) % len(FILLER_THINGS)]
        items.append((None,
                      tpl.format(mod=mod, thing=thing, other=other),
                      tagtpl.format(mod=mod),
                      f"Routine maintenance in {mod} touching {thing}. "
                      f"No behavioural change beyond {other}."))

    # Interleave so targets are not clustered at the front, and spread ages.
    rng.shuffle(items)
    for idx, (key, summary, tags, raw) in enumerate(items):
        entry_id = idx + 1
        if key:
            key_to_id[key] = entry_id
        rows.append({
            "id": entry_id, "summary": summary, "tags": tags,
            "raw_content": raw,
            "created_at": now - rng.uniform(0, 60 * 24 * 3600),
            "project_id": PROJECT, "conversation_id": f"conv-{idx % 12}",
        })
    return rows, key_to_id


def seed_store(rows: Sequence[dict], path: str):
    """Populate a real SQLiteStore so FTS5 triggers do their normal work."""
    from memory.sqlite_store import SQLiteStore
    store = SQLiteStore(filepath=path)
    with sqlite3.connect(path) as conn:
        for r in rows:
            conn.execute(
                "INSERT INTO entries (id, summary, tags, raw_content, embeddings,"
                " created_at, project_id, conversation_id)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (r["id"], r["summary"], r["tags"], r["raw_content"], None,
                 r["created_at"], r["project_id"], r["conversation_id"]))
        conn.commit()
    return store


# --------------------------------------------------------------------------- #
# Runners — each returns a ranked list of entry ids for a query
# --------------------------------------------------------------------------- #

class GrepRunner:
    """
    The cheapest possible baseline: literal substring scan over each memory's
    summary + tags + raw_content, scored by how many query words appear. No
    SQL ranking, no BM25, no ML — this is "does the vector stack (or even FTS)
    earn its complexity over grep?" (item 24). Rank by match count desc.
    """
    name = "grep_only"

    def __init__(self, store, rows):
        self.docs = [(r["id"],
                      (r["summary"] + " " + r["tags"] + " " + r["raw_content"]).lower())
                     for r in rows if r.get("project_id") == PROJECT]

    def search(self, query: str, k: int) -> List[int]:
        words = [w for w in "".join(c if c.isalnum() else " "
                                    for c in query.lower()).split() if len(w) > 1]
        scored = []
        for cid, blob in self.docs:
            hits = sum(1 for w in words if w in blob)
            if hits:
                scored.append((hits, cid))
        scored.sort(key=lambda x: -x[0])
        return [cid for _, cid in scored[:k]]


class FtsRunner:
    """Sparse only: SQLite FTS5 bm25. No ML dependencies at all."""
    name = "fts5_only"

    def __init__(self, store, rows):
        self.store = store

    def search(self, query: str, k: int) -> List[int]:
        hits = self.store.search_fts(query, top_k=k, project_id=PROJECT)
        return [cid for cid, _ in hits]


class DenseRunner:
    """Dense only: the project's own VectorSearcher (local model, no API)."""
    name = "dense_only"

    def __init__(self, store, rows):
        from memory.vector_search import VectorSearcher
        from memory.doc import build_embed_doc
        from config import DEFAULT_CONFIG
        self.vs = VectorSearcher(model_name=DEFAULT_CONFIG.vector_model)
        entries = {r["id"]: {"summary": r["summary"], "tags": r["tags"].split(),
                             "raw_content": r["raw_content"]} for r in rows}
        self.vs.index_data(entries)

    def search(self, query: str, k: int) -> List[int]:
        return [cid for cid, _ in self.vs.search(query, top_k=k)]


class HybridRunner:
    """Stage 1 as shipped: dense + sparse fused with RRF."""
    name = "hybrid_rrf"

    def __init__(self, store, rows):
        self.store = store
        self.dense = DenseRunner(store, rows)

    def search(self, query: str, k: int) -> List[int]:
        vec = self.dense.vs.search(query, top_k=k * 4)
        fts = self.store.search_fts(query, top_k=k * 4, project_id=PROJECT)
        rrf: Dict[int, float] = {}
        for rank, (cid, _) in enumerate(vec):
            rrf[cid] = rrf.get(cid, 0.0) + 1.0 / (60 + rank + 1)
        for rank, (cid, _) in enumerate(fts):
            rrf[cid] = rrf.get(cid, 0.0) + 1.0 / (60 + rank + 1)
        return [cid for cid, _ in sorted(rrf.items(), key=lambda x: -x[1])][:k]


class FullPipelineRunner:
    """
    Stage 1 + the cross-encoder, at the thresholds this project shipped with.
    Stage 3 is deliberately NOT run.

    Every knob this row depends on is pinned rather than read from config.
    That is not defensiveness — it has already gone wrong twice. First
    `retrieval_mode` defaulted to "select" and this runner quietly measured the
    selector; then `memory_rerank` defaulted to False and all three legacy rows
    collapsed onto `hybrid_rrf`, reporting identical numbers under three
    different names. A benchmark that inherits the defaults it exists to
    question stops being a benchmark the moment those defaults change.
    """
    name = "legacy_xenc"

    def __init__(self, store, rows):
        from memory.pipeline import MemoryPipeline
        from memory.reranker import (DEFAULT_FLOOR, DEFAULT_CONFIDENT,
                                     DEFAULT_MARGIN)
        from config import DEFAULT_CONFIG
        self.pipe = MemoryPipeline(store, config=DEFAULT_CONFIG,
                                   index_path=None)
        self.pipe.retrieval_mode = "vector"     # not the selector
        self.pipe.use_rerank = True             # the stage under test
        self.pipe.floor = DEFAULT_FLOOR         # documented defaults, not
        self.pipe.confident = DEFAULT_CONFIDENT # whatever settings.json says,
        self.pipe.margin = DEFAULT_MARGIN       # so the row is comparable
        self.pipe.recency_weight = 0.25         # across machines and edits
        self.pipe._ensure_index()

    def search(self, query: str, k: int) -> List[int]:
        import asyncio
        return asyncio.run(self.pipe.search(query, top_k=k, project_id=PROJECT))


class NoRecencyRunner(FullPipelineRunner):
    """Identical, with the recency multiplier disabled — isolates its cost."""
    name = "legacy_xenc_no_recency"

    def __init__(self, store, rows):
        super().__init__(store, rows)
        self.pipe.recency_weight = 0.0


class NoFloorRunner(FullPipelineRunner):
    """
    Cross-encoder as a pure RANKER: score and sort, but never hard-drop.

    Separates two things the shipped numbers conflate. If recall here returns
    to stage 1's level, the cross-encoder's ordering is harmless and only the
    relevance floor was destroying results — keep it, fix the threshold. If
    recall stays down, the ordering itself pushes correct answers out of the
    top-k and the stage should go entirely, floor or no floor.
    """
    name = "legacy_xenc_no_floor"

    def __init__(self, store, rows):
        super().__init__(store, rows)
        self.pipe.floor = -1e9        # nothing is ever below it
        self.pipe.confident = 1e9     # never "confident" -> never short-circuit


"""
No "all summaries" runner appears in the ranked table on purpose: that design
does no ranking, so recall@k for it is 100% at k=len(corpus) and meaningless
at k=5. `report_cost` below prices it instead, which is the honest comparison.
"""


def estimate_tokens(text: str) -> int:
    """~4 chars/token, the same approximation thinking/cache_manager.py uses."""
    return len(text) // 4


def report_cost(rows: Sequence[dict]):
    """
    What it costs to skip retrieval entirely and let a cheap model read
    everything. This is the number that decides whether the vector stack is
    worth its dependencies at a given corpus size.
    """
    per_entry = []
    for r in rows:
        block = f"ID {r['id']}: {r['summary']} [{r['tags']}]"
        per_entry.append(estimate_tokens(block))
    total = sum(per_entry)
    avg = total / len(per_entry)

    print(f"\nfull-corpus selector prompt (summaries + tags only)")
    print("-" * 76)
    print(f"  {len(rows)} memories -> ~{total:,} tokens "
          f"(~{avg:.0f} tokens/memory)")
    print(f"  recall by construction: 100%  (nothing can be missed)")
    print(f"\n  projected prompt size at other corpus sizes:")
    for n in (100, 500, 1_000, 5_000, 10_000, 50_000):
        toks = int(avg * n)
        # gemini-3.6-flash / haiku-class pricing, input side, order-of-magnitude
        usd = toks / 1_000_000 * 0.10
        verdict = ("trivial" if toks < 50_000 else
                   "fine" if toks < 200_000 else
                   "needs a prefilter")
        print(f"    n={n:>6,}  ~{toks:>9,} tok  ~${usd:>7.4f}/query   {verdict}")
    print(f"\n  (a prefilter only becomes necessary where the last column says "
          f"so;\n   below that, retrieval can only LOSE recall it cannot gain.)")


# --------------------------------------------------------------------------- #
# Scoring
# --------------------------------------------------------------------------- #

def evaluate(runner, key_to_id, ks=(1, 3, 5, 10, 20)) -> dict:
    maxk = max(ks)
    per_flavour: Dict[str, List[Tuple[int, Optional[int]]]] = {}
    per_query: List[Tuple[str, str, Optional[int]]] = []
    latencies = []
    ESCALATIONS.n = 0
    for query, key, flavour in QUERIES:
        target = key_to_id[key]
        t0 = time.perf_counter()
        try:
            ranked = runner.search(query, maxk)
        except Exception as e:                       # a runner may be unavailable
            ranked = []
            print(f"    !! {runner.name} failed on {query!r}: "
                  f"{type(e).__name__}: {e}")
        latencies.append((time.perf_counter() - t0) * 1000)
        pos = ranked.index(target) + 1 if target in ranked else None
        per_flavour.setdefault(flavour, []).append((target, pos))
        per_query.append((query, flavour, pos))

    out = {"name": runner.name, "ms_per_query": sum(latencies) / len(latencies)}
    out["_per_query"] = per_query
    out["escalations"] = ESCALATIONS.n
    all_pos = [p for _, _, p in per_query]
    for k in ks:
        out[f"recall@{k}"] = sum(1 for p in all_pos if p and p <= k) / len(all_pos)
    out["mrr"] = sum((1.0 / p) if p else 0.0 for p in all_pos) / len(all_pos)
    for flavour, v in per_flavour.items():
        hits = [p for _, p in v]
        out[f"{flavour}_recall@5"] = sum(1 for p in hits if p and p <= 5) / len(hits)
        out[f"{flavour}_recall@20"] = sum(1 for p in hits if p and p <= 20) / len(hits)
    out["_per_flavour"] = per_flavour
    return out


def fmt_row(r: dict) -> str:
    esc = r.get("escalations", 0)
    esc_cell = f"{esc}/{len(QUERIES)}" if esc else "-"
    return (f"{r['name']:<22} "
            f"{r['recall@1']:>6.0%} {r['recall@3']:>6.0%} {r['recall@5']:>6.0%} "
            f"{r['recall@10']:>6.0%} {r['recall@20']:>6.0%} "
            f"{r['mrr']:>6.2f} {r['ms_per_query']:>8.1f} {esc_cell:>7}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=80,
                    help="filler memories on top of targets+distractors")
    ap.add_argument("--only", default="", help="comma-separated runner names")
    args = ap.parse_args()

    rows, key_to_id = build_corpus(args.n)
    print(f"corpus: {len(rows)} memories "
          f"({len(TARGETS)} targets, {len(DISTRACTORS)} distractors, "
          f"{args.n} filler)")
    print(f"queries: {len(QUERIES)}  "
          f"({sum(1 for _,_,f in QUERIES if f==PRECISE)} precise, "
          f"{sum(1 for _,_,f in QUERIES if f==VIBECODER)} vibecoder, "
          f"{sum(1 for _,_,f in QUERIES if f==PARAPHRASE)} paraphrase)")

    tmp = tempfile.mkdtemp(prefix="aeve_eval_")
    db = os.path.join(tmp, "eval_memory.db")
    store = seed_store(rows, db)
    print(f"store seeded at {db}\n")

    candidates = [GrepRunner, FtsRunner, DenseRunner, HybridRunner,
                  FullPipelineRunner, NoRecencyRunner, NoFloorRunner]
    if args.only:
        wanted = {s.strip() for s in args.only.split(",")}
        candidates = [c for c in candidates if c.name in wanted]

    print(f"{'runner':<22} {'R@1':>6} {'R@3':>6} {'R@5':>6} {'R@10':>6} "
          f"{'R@20':>6} {'MRR':>6} {'ms/q':>8} {'esc':>7}")
    print("-" * 86)
    results = []
    for cls in candidates:
        try:
            runner = cls(store, rows)
        except Exception as e:
            print(f"{cls.name:<22} unavailable ({type(e).__name__}: "
                  f"{str(e)[:40]})")
            continue
        r = evaluate(runner, key_to_id)
        results.append(r)
        print(fmt_row(r))

    print("\n`esc` = queries where stage 2 declined to decide and escalated to "
          "the\nselector. The harness blocks that call, so those rows fall back "
          "to the\nstage-2 ranking — in the real pipeline the selector answers "
          "them.")

    print("\nby query flavour (recall@5 / recall@20)")
    print("-" * 76)
    print(f"{'runner':<22} {'precise':>16} {'vibecoder':>16} {'paraphrase':>16}")
    for r in results:
        cells = []
        for f in (PRECISE, VIBECODER, PARAPHRASE):
            a, b = r.get(f"{f}_recall@5"), r.get(f"{f}_recall@20")
            cells.append(f"{a:.0%} / {b:.0%}" if a is not None else "n/a")
        print(f"{r['name']:<22} {cells[0]:>16} {cells[1]:>16} {cells[2]:>16}")

    # Which queries are MISSED entirely, and by how much. A target absent from
    # the pool at k=20 is unrecoverable: the selector never sees it.
    print("\nmisses (target absent from top-20 => selector cannot recover it)")
    print("-" * 76)
    for r in results:
        misses = [(q, f) for q, f, pos in r["_per_query"] if pos is None]
        if not misses:
            print(f"  {r['name']}: none")
            continue
        print(f"  {r['name']}: {len(misses)}")
        for q, f in misses:
            print(f"      [{f}] {q!r}")

    report_cost(rows)

    print("\nNOTE: recall@20 is the CEILING on the LLM selector. A target that "
          "\nnever enters the candidate pool cannot be selected by any model.")
    print("`hybrid_rrf` IS the current default's retrieval stage — with the "
          "cross-encoder\noff, memory feeds the selector exactly that pool. "
          "The `legacy_xenc*` rows pin\nthe old cross-encoder path so it stays "
          "measurable after being switched off.")
    return results


if __name__ == "__main__":
    main()
