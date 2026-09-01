# Aeve — Architecture

Aeve is a local-first, single-user desktop coding agent. It runs entirely on the
user's machine: a FastAPI backend driving a two-phase ReAct engine, fronted by a
frameless pywebview desktop window. It edits real repositories through a
sandboxed tool layer, remembers past work, understands code structurally through
a symbol graph, and is resilient to slow/failed model providers.

This document describes the whole system in detail: the request lifecycle, every
major subsystem, the data it stores, and the design decisions behind them.

---

## 1. Design philosophy

A few principles recur throughout the codebase and explain most of its shape:

- **Local-first and single-user.** Everything runs on `127.0.0.1`. State lives in
  `~/.aeve` (global) and `<project>/.aeve` (per-project). There is no cloud
  component. Because the API can run arbitrary shell, loopback binding is *not*
  treated as access control — a per-process token gates every request.
- **Two-phase ReAct.** A task is split into a read-only **research** phase (build
  understanding, never edit) and a **execution** phase (make the change). Cheap
  turns skip phases they don't need.
- **The model is a constant; the harness is the lever.** Aeve invests heavily in
  scaffolding around the model — planning, a symbol graph, memory retrieval,
  provider fallback, verification — so that a mid-tier fast model produces
  reliable results.
- **Every failure has one recorded reason.** Runs end for exactly one reason
  (done / error / cancelled / budget / interrupted), and that reason is stored so
  a later "try again" knows what happened.
- **Telemetry must never break the run.** Logging, accounting, and UI streaming
  are all best-effort and swallow their own errors.
- **Degrade toward doing the work.** When a subsystem is unavailable (embedder
  missing, no git, no compiler), Aeve falls back to a simpler path rather than
  failing — because silently doing nothing is the worst outcome.

---

## 2. High-level architecture

```mermaid
flowchart TB
  subgraph Desktop["Desktop shell (aeve_desktop.py)"]
    WV["pywebview window<br/>frameless, draws its own header"]
  end
  subgraph Frontend["Static SPA (static/js/*)"]
    UI["chat view · timeline · settings · file panel"]
  end
  subgraph Server["FastAPI server (aeve_server.py)"]
    MW["auth + origin middleware"]
    RT["~50 REST routes"]
    SSE["/api/events (SSE)"]
    ER["EngineRunner<br/>(dedicated event-loop thread)"]
  end
  subgraph Engine["Engine (core.py — AeveAgent)"]
    TRI["triage"]
    MEM["memory retrieval"]
    PLAN["planner"]
    RES["research phase<br/>(ThinkingOrchestrator)"]
    TO["trade-off matrix"]
    GATE["plan gate"]
    EXE["execution phase<br/>(OutputOrchestrator)"]
    VER["verify + build self-check"]
    DONE["completion + walkthrough"]
  end
  subgraph Tools["Tool layer (thinking/executor.py)"]
    RD["read / grep / find_symbol / aeve_read"]
    ED["aeve_edit / multi_edit / write_file / patch"]
    SH["bash (thinking/shell.py)"]
    SEC["security.py policy + path sandbox"]
  end
  subgraph Intel["Code intelligence"]
    GRAPH["aeve_graph (symbol graph, SQLite)"]
    SEMI["semantic_index (jina embeddings)"]
    RM["repo-map (PageRank)"]
  end
  subgraph Store["Persistence"]
    LTM["long-term memory (SQLite + FTS5)"]
    WM["working memory (conversation turns)"]
    CP["checkpoints (shadow git)"]
    RUNS["runs.jsonl / perf-*.md / ui_stream.jsonl"]
  end

  WV --> UI --> RT
  MW --> RT
  RT --> ER --> Engine
  Engine --> Tools
  Engine --> Intel
  Engine --> Store
  Engine -. events .-> SSE -. stream .-> UI
  Tools --> SEC
  Intel --> GRAPH & SEMI & RM
```

The layers, top to bottom: a **desktop shell** hosts a **static single-page UI**;
the UI talks to a **FastAPI server**; the server hands each task to the **engine**
on a dedicated thread; the engine drives the model through **tools** and consults
**code intelligence** and **memory**; everything the engine does streams back to
the UI as events.

---

## 3. Entry points & boot

**`aeve_desktop.py`** is the real launcher. It picks a free loopback port
(`AEVE_PORT` env, else probes 8000–8019), starts `uvicorn` on a daemon thread,
polls until the server answers, then opens a frameless `webview.create_window`
pointed at `http://127.0.0.1:<port>`. A `DesktopApi` object is exposed to
JavaScript (`js_api`) to provide native window controls the frameless UI can't
get from the OS: minimize/maximize, manual edge-drag resize (clamped to
960×620), close, and a native folder-picker dialog.

**`bootstrap.py`** provides `get_app_dir() → ~/.aeve` (the stable global state
dir) and `ensure_dependencies()` — idempotent, lock-guarded — which ensures `uv`
and a Node/`npx` environment (installed into `~/.aeve/node_env`) exist. Node is
best-effort: a failure only degrades npm-based MCP servers, it never blocks
startup. Python dependency auto-sync is deliberately disabled on Windows to avoid
file-lock/C-extension corruption.

**`Start Aeve.bat`** is the double-click launcher: it creates a `.venv` on first
run, verifies the core imports and repairs them with `pip install -e .`, opens a
second PowerShell window that live-tails `~/.aeve/logs/aeve.log`, and launches
`aeve_desktop.py`.

**`run_aeve.py`**, despite the name, is *not* the app launcher — it is a small
CLI for the `aeve_anchor` symbol-table engine (read/write symbols by marker id).

---

## 4. The server (`aeve_server.py`)

A `FastAPI` app (~2,000 lines, ~50 routes). It is the boundary between the UI and
the engine.

### Security middleware

One `http` middleware gates every request. `PUBLIC_PATHS` (`/`, favicon, the
OpenRouter OAuth callback) and `/static/*` bypass it; everything else requires
both an allowed `Origin` (restricted to `127.0.0.1`/`localhost`) and a matching
per-process token in a request header. The token is minted once
(`secrets.token_urlsafe(32)`, stored `0600`, encrypted at rest) and there is
deliberately **no endpoint that hands it out**: the server injects
`window.AEVE_TOKEN` into the served HTML and monkey-patches `window.fetch` to
attach the header, so possessing the token requires being able to read the page.

### Route surface

Grouped by area: **auth** (`/api/auth/*` — local email/password with PBKDF2,
Google/enterprise placeholders), **projects** CRUD + selection + file-stats +
folder browse, **conversations** CRUD, **task** run/status/stop/resumable +
`/api/events` (SSE) + HITL question/answer, **checkpoints** list/restore,
**settings/theme/rate-limit/mcp-config/semantic-tier**, **memory**
status/entries/delete/open-folder, **changes/diff** (the "N files changed"
review bar, computed from `git diff HEAD --numstat`), and **files**
content/upload.

### Request flow: HTTP → engine

1. `POST /api/projects/{p}/conversations/{c}/messages` validates the project and
   conversation, returns **409 if a task is already running** (one task at a time,
   by design), appends the user message, and auto-titles the chat from the first
   line.
2. **Slash commands are intercepted before the engine.** `/undo`, `/checkpoints`,
   `/commit`, `/help` run synchronously with no model. `/resume` loads the durable
   run-state journal, rewrites the message into a resume prompt, and forces
   `force_task_depth="direct"` (research was already paid for).
3. A real task builds a coroutine that binds the workspace
   (`executor.set_workspace` + `reset_task_state`) and calls
   `AeveAgent.process_user_request(...)`.
4. That coroutine runs on **`EngineRunner`** — a daemon thread with *its own*
   asyncio event loop — because the engine sometimes blocks its loop with sync CPU
   work (embeddings, tree-sitter, pip); running it on the server loop used to
   freeze the UI and make Stop do nothing. Completion is delivered back to the main
   loop via `call_soon_threadsafe`.
5. The POST returns immediately; results stream over SSE.

### Live event streaming

The engine writes structured events (`AGENT_THINKING`, `TOOL_CALL`,
`TOOL_RESULT`, `PHASE`, `TRADE_OFF_MATRIX`, `ERROR`, `QUESTION`, …) to
`~/.aeve/ui_stream.jsonl` via `memory.ui_stream.stream_logger`. The server
monkey-patches that writer so every event is *also* fanned out to SSE
subscribers (per-client `asyncio.Queue`, dropped when a client backs up) and
buffered on the current task (capped, field-clipped). `GET /api/events` (SSE,
token-authenticated `fetch` stream — not `EventSource`, which can't set the
header) optionally replays a snapshot scoped to the requesting conversation
(so another chat's tool output, which can include file contents, isn't leaked),
then streams live with a keepalive ping. **There is no websocket.**

### Human-in-the-loop

`FastAPIUIBridge` implements three callbacks: `ask_user_callback` (the trade-off
matrix), `ask_user_string_callback` (the dangerous-op **approval gate** — refuses
on a 300s timeout), and `ask_plan_callback` (the **plan gate** — proceeds on a
180s timeout). Each pending question owns its own `asyncio.Event` and the engine
loop it waits on, so concurrent waiters can't cross answers; `POST /api/answer`
wakes the right waiter via `call_soon_threadsafe`.

### Cancellation

`POST /api/task/stop` does four things: a cooperative `agent.stop()`, release any
pending question, `runner.cancel()`, and a watchdog that re-cancels every 0.5s and
force-finalizes the UI at 5s if the engine is wedged in blocking sync code. A
per-run generation stamp (`gen`) keeps late events from a zombie run out of the
next task.

### Startup hooks

On startup the server captures the main loop for the event hub, warms the memory
embedder on a background thread (so the first turn doesn't hang ~45s on a cold
load), and **pre-builds the active project's symbol graph + semantic index** on a
daemon thread so the first `find_symbol` after launch is instant. Adding a
project triggers the same prebuild.

---

## 5. The request lifecycle (`core.py` — `AeveAgent`)

`AeveAgent.process_user_request` is the spine of the system. Every turn passes
through it. The stages, in order:

1. **Working memory** — load the verbatim conversation history for this
   conversation.
2. **Active-set binding** — bind this conversation + turn number for referential
   grounding (see §12).
3. **Triage** — decide `CHAT` / `ASK` / `TASK`, and for tasks `DIRECT` /
   `DELIBERATE`, in at most one router-model call (see §6).
4. **CHAT** short-circuits: one model call, no tools, no long-term memory write,
   return.
5. **Long-term memory retrieval** — build a retrieval query (expanded from history
   if the message is a vague back-reference), then fetch relevant past work,
   scoped to the project and excluding this conversation's still-verbatim turns
   (see §11).
6. **Task preamble** (tasks only) — create the durable resume journal and take a
   pre-task checkpoint before anything can change on disk.
7. **DIRECT fast path** — greenfield/self-contained work skips research and the
   trade-off matrix. If the task is a substantial build, a **planner** drafts a
   concrete file-by-file implementation plan (see §8), which goes through the plan
   gate and is handed to execution. Small scoped fixes skip planning and go
   straight to execution.
8. **DELIBERATE path** — the research phase (§7) explores the codebase read-only
   and produces a decision; the trade-off matrix weighs approaches and picks one;
   `ASK` turns stop here and return the answer.
9. **Plan gate** — the chosen approach is written to an `implementation_plan.md`
   artifact and shown for approve / reject / correct before any tokens are spent on
   execution. Unattended runs proceed on timeout so the gate never strands a run.
10. **Execution** — the output phase applies the change (§7).
11. **Verification** — syntax/compile-check every touched file; failures feed a
    bounded fix loop (§13).
12. **Build self-check** (planned builds only) — a focused pass that writes a
    non-interactive test/smoke check, runs it, and fixes real runtime failures,
    *before* the commit.
13. **Git auto-commit** — the files Aeve touched are committed to the user's own
    repo (opt-out).
14. **Completion check** — a cheap model call asks "did this do everything the
    request asked?" (not just "does it compile").
15. **Walkthrough** — an after-the-fact document assembled from run facts (files
    changed, verification result, commit sha), not a second model call.
16. **Persist** — write the turn to working memory and, for real tasks, a
    model-written summary + tags to long-term memory. Every exit path (success,
    error, cancel, budget, interrupt) records *something*, so no run vanishes.

The **budget** brackets every stage as a timed "phase" (see §15), which is what
drives the timeline the user sees.

---

## 6. Triage / routing (`thinking/triage.py`)

Not every message needs the full pipeline. Triage answers two questions in at
most one small router-model call:

- **Mode:** `CHAT` (social / about-Aeve), `ASK` (a question about the code —
  read, don't change), or `TASK` (change something).
- **Depth** (for tasks): `DIRECT` (self-contained: a greenfield build, a small
  scoped fix, or explicit instructions — no design to weigh) or `DELIBERATE`
  (needs understanding existing code, spans files, or has real design choices).

Cheap deterministic heuristics catch the obvious cases first (regexes for
greetings, write-verbs, "continue"/"try again" continuations, greenfield artifact
nouns, small-fix phrasings, existing-code references), so `"hi"` costs zero
routing tokens. Only genuinely ambiguous turns pay for the classifier. The
direction of caution is deliberate: it never declares `TASK` on its own for
anything ambiguous (silently not doing work is the worst failure), and it only
declares `DIRECT` on clear greenfield/small-fix signals — everything else defers
to the model and falls back to `DELIBERATE`.

A safety net: if a `CHAT` reply emits a tool call as text (the model deciding it
actually needed to act), the turn is re-routed as a task.

---

## 7. The two-phase engine

### Research phase (`thinking/orchestrator.py` — `ThinkingOrchestrator`)

A read-only ReAct loop. The system prompt forbids edits; the tool layer *enforces*
it (mutating tools are filtered out, and shell writes are refused). The first
message is enriched with three things, most-specific last: a **repo-map** (the
most-referenced symbols by file, PageRank-ranked), an auto-retrieved **RELEVANT
CODE** block (the bodies of symbols the local semantic index matched to the
request), and the task + memory context. An **active-set** grounding block is
appended last (outside the cached prefix) so the model can resolve "it"/"that
file".

The loop runs until the model stops calling tools or hits its ceilings. Two
recent convergence controls keep it from browsing forever: a step only counts as
*progress* if it fetched genuinely **new** information (a dedup "you already read
this" pointer does not), two consecutive unproductive steps converge the phase
early, the dynamic step ceiling is capped at 26 (down from 50), and a one-time
nudge at step 12 pushes the model to commit to its findings. Read-only
parallel-safe tool calls in a single turn run concurrently.

When research ends, the system prompt is swapped and the **trade-off matrix** is
generated (`thinking/tradeoff.py`): an Instructor-forced Pydantic
`TradeOffMatrix` of 1–4 approaches with pros/cons/risk and a recommended index.
If ambiguous, the matrix pauses for a human choice; otherwise the recommended
option becomes the decision. The matrix call re-sends the research transcript
with long tool outputs condensed to head+tail (in a copy — live history keeps
every byte for the execution handoff).

### Execution phase (`thinking/output_orchestrator.py` — `OutputOrchestrator`)

A second ReAct loop, this one with the full edit toolset. It receives the task,
the memory context (in direct mode, where no research phase saw it), and the
decision-to-implement (which, for a planned build, *is* the concrete plan). In
direct mode it also gets the repo-map and the RELEVANT CODE block. The prompt
tells it to read whole files in one call (never page in fixed slices), follow the
plan file-by-file when one is present, batch independent edits, and finish with
the exact marker `# Execution Complete`. Before that marker is accepted, edited
files are syntax-verified; failures come back as more work. An idle model that
stops calling tools without the marker gets three nudges, then its last message is
taken.

Both loops share resilience machinery: malformed tool-call JSON is repaired before
it poisons the transcript, error tracebacks are condensed as they age, non-zero
shell exits from searches ("no match") are not counted as failures, and three
genuine failures in a row abort the phase with a summary of what did land on
disk.

---

## 8. Planning (`thinking/planner.py`)

Greenfield builds route `DIRECT`, which correctly skips research (nothing on disk
to study) — but skipping *planning* too was what made the model improvise the
file layout mid-build and thrash. The planner closes that gap: for a substantial
build (`wants_plan`, mirroring triage's greenfield signals), one model call with
no tools turns the task into a concrete plan — Goal / Files (`[NEW]`/`[MODIFY]`
per file, in build order) / Build order / Verification / Risks. That plan is
written to the same `implementation_plan.md` artifact the deliberate path uses,
shown at the same approval gate, and handed to execution as the decision to
implement. It is entirely best-effort: any failure leaves the plain one-line
"do exactly what the task asks" decision in place. Small scoped fixes never
trigger it.

---

## 9. The tool layer (`thinking/executor.py`)

Tools are the only way the engine touches the world. `execute_tool(name, args,
…)` dispatches to per-tool handlers. Per-task state (the bound workspace, touched
files, seen reads/searches) lives in `ContextVar`s so concurrent requests in
different projects can't clobber each other.

**Reading:** `find_symbol` (locate a definition — runs a lexical and a semantic
pass concurrently), `aeve_read` (a symbol's body plus the signatures it depends
on, ~a tenth of whole-file cost), `grep`, `read` (whole file in one call, capped
at 40k chars head+tail — large enough that a normal source file returns
complete), `ls`, `glob`. Reads and searches are **deduped** within a task: an
identical repeat returns a "you already have this" pointer instead of re-fetching,
which stops the model looping.

**Editing:** `aeve_edit` (a scoped SEARCH/REPLACE within a batch label),
`multi_edit` (a coordinated set applied as one transaction), `write_file` (new
files, including several in one call), `patch` (symbol-less files), plus
`make_dir`/`move_path`/`delete_path`.

**Running:** `bash` / `bash_background` through the shell layer (§17); every
command is classified by the security policy (§16) before it runs.

**Auto code retrieval:** `relevant_code_for(task)` runs the local semantic index
*on the task automatically* — the code embedder ranks every symbol in the repo by
meaning against the request and the top matches come back with their real bodies,
which the orchestrators inject as the RELEVANT CODE block. This is the automatic
half of `find_symbol`: the model no longer has to decide to search. It falls back
to the lexical index when the embedder is cold, and to nothing (the model reads
as before) when the graph is empty.

---

## 10. Prompts (`thinking/prompts.py`, `prompt_engine.py`)

Prompts are assembled from XML-tagged blocks, each of which "earns its tokens" by
changing what the model *does* (a tool preference, a rule with a concrete
trigger, an output contract). `PromptEngine` composes phase-specific system
prompts: research gets the tool guide, ask-rules, planning-mode, and the
implementation-plan format; execution gets execution-mode, the walkthrough
contract, and (in direct mode) a self-serve "read it yourself first" block.
Dynamic content (the system-context block with OS/shell/cwd, the active-set
grounding, project rules) is appended *last* so the stable prefix stays
cache-friendly. Prompt caching is applied per-provider by `cache_manager`.

---

## 11. Code intelligence

### Symbol graph (`aeve_graph/`)

A language-agnostic symbol graph, built with tree-sitter, persisted in SQLite,
refreshed incrementally.

- **Discovery** (`index.py: walk`) prefers git's own view of the repo (`git
  ls-files` tracked + untracked-not-ignored), which hands the "code vs
  dependency" decision to `.gitignore`; a filesystem walk with a hardcoded skip
  list is the non-git fallback. A `.aeveignore` trims further.
- **Change detection** is cheapest-first: git diff (the only method that reports
  deletions/renames) → stat (mtime+size match → skip untouched) → hash (touched
  but identical → skip). Only survivors are parsed.
- **Extraction** (`extract.py`) is fully data-driven: tree-sitter parsers from
  `tree_sitter_language_pack`, per-language `queries/<lang>-tags.scm` for symbols
  and `-relations.scm` for imports/inheritance, and `conventions.json` for
  extensions. A "node" carries kind, name, dotted `qname`, signature (first line,
  ≤200 chars), line span, and a 50-line "batch" window index used as edit
  coordinates. A registered language missing its `tags.scm` is recorded in
  `MISSING_SYMBOL_QUERIES` and surfaced rather than silently producing an empty
  index.
- **Storage** (`store.py: GraphStore`) is SQLite: `files`, `nodes`, `edges`
  (`CONTAINS` structural, `IMPORTS`/`INHERITS` resolved), `raw_rel` (unresolved
  relations captured at parse time), `meta` (git head). The connection uses
  **WAL + a 30s busy timeout** so the startup prebuild and the per-task build can
  touch the same `graph_<key>.db` from different threads without "database is
  locked". (A contentless `node_fts` FTS5 table is populated but never queried —
  its upkeep is best-effort so it can never fail the build.)
- **Resolution** (`resolve.py: ImportResolver`) matches an import's module string
  against indexed file paths, then *verifies* the candidate against the graph's
  own definitions (the file must actually define the imported name), producing a
  confidence-scored edge. No per-language code — only path conventions.

### Repo-map (`aeve_graph/repomap.py`)

A hand-rolled PageRank (no aider/networkx dependency) over the `IMPORTS`/`INHERITS`
edges: an edge `s→t` means `s` depends on `t`, so rank accumulates on
widely-depended-upon symbols. `build_map` renders the highest-ranked symbols'
signatures grouped by file, token-bounded (~4 chars/token, capped per file). This
is the orientation block injected into the first message.

### Semantic search (`thinking/semantic_index.py`)

An optional meaning-based layer over `find_symbol`. Each symbol is embedded as
`"<qname> <signature>"` with a code embedder (default
`jinaai/jina-embeddings-v2-base-code`); a query is ranked by cosine similarity —
so "make it harder to play" reaches `AIPlayer` with no shared words. Vectors are
cached in-process and on disk as `.npz`, keyed by a signature of the symbol set so
an unchanged corpus never re-embeds. `prebuild(root)` builds the graph and embeds
all symbols up front (run at startup / on project add). A transformers-compat
shim re-provides a function newer transformers removed, so jina loads without a
version pin. Fully guarded: if the embedder is missing, every entry point returns
`None` and `find_symbol` falls back to lexical + a programming thesaurus.

---

## 12. Memory (`memory/`)

Two physically separate stores, deliberately not conflated.

### Long-term memory (`sqlite_store.py: SQLiteStore`)

Distilled records of *finished* tasks. Table `entries` (summary, tags,
`raw_content`, embeddings, `created_at`, `project_id`, `conversation_id`), mirrored
into an external-content **FTS5** index (`entries_fts` over summary + tags +
raw_content) kept in sync by triggers, and mirrored again to greppable markdown
files next to the DB. Each finished turn is distilled by `summarizer.py` into a
model-written, content-shaped 2–4 sentence summary plus lowercase keyword tags
(the summary describes *what changed*, deliberately avoiding a fixed "Task:"
prefix that would pull every embedding toward a shared centroid).

### Working memory (`conversation.py: ConversationStore`)

Verbatim, ordered, append-only conversation turns — this answers "what did we
just do?", a recency question retrieval can't. Loading fits the history to a token
budget by keeping the last few turns whole, dropping older ones with a single
*stable* elision note (no varying count, which would bust the prompt cache), and
truncating any single oversized message body rather than dropping turns.
`elided_before` returns the boundary between what's still verbatim and what has
scrolled out.

### Retrieval (`pipeline.py`, `select.py`)

`MemoryPipeline.get_context` has two modes:

- **`select`** (default): below `memory_full_scan_max` (800) memories, *every*
  scoped summary is handed to a cheap selector model — because below that size
  retrieval can only lose recall. Above it, an FTS5 keyword prefilter and (when a
  sentence-transformer is available) a semantic prefilter each rank the corpus,
  the two orders are fused by **Reciprocal-Rank Fusion** (k=60), and the survivors
  go to the selector, which still decides. The semantic prefilter is a no-op below
  800 by construction.
- **`vector`**: the classic dense (FAISS/MiniLM) + sparse (FTS5) → optional
  cross-encoder rerank → LLM-selector funnel. The cross-encoder is off by default
  (measured to lose recall at these corpus sizes).

The retrieval query is expanded from history when the message is a vague
back-reference (`query.py: build_retrieval_query`). The
`exclude_conversation_after` window hides this conversation's *still-verbatim*
entries (recalling them would pay twice) while letting its *elided* entries
resurface.

### Directives (`directives.py`)

Standing instructions ("from now on always run tests") extracted from user
messages and stored as checklist lines in a hand-editable `AEVE_RULES.md` at the
project root, injected into the system prompt on every run.

### Flight recorder (`runlog.py`)

Every LLM call, tool call, phase, and run boundary is appended to
`~/.aeve/logs/runs.jsonl` (rotated at 8MB), with secrets redacted *before*
truncation. This is what reconstructs a failed run without screenshots.

---

## 13. Verification & completion (`thinking/verify.py`, `completion.py`)

`run_verification` syntax/compile-checks every touched file per language
(`py_compile`, `node --check`, `tsc --noEmit`, `g++ -fsyntax-only`, `cargo
check`, `gofmt`, in-process JSON/TOML/YAML parse, …). Syntax-only is deliberate:
a check that fails for reasons the agent can't fix (a missing library, an
unrelated failing test) is worse than none. A missing toolchain reports
"unknown", never "broken". Failures feed a **bounded fix loop** (re-run
execution with a minimal-fix task, at most N rounds). For planned builds, the
**build self-check** goes further — it writes and runs an actual non-interactive
test, catching runtime failures a syntax pass never would. The **completion
check** then answers the different, more important question: did the change do
*everything* the request asked? It reports, it never blocks.

---

## 14. Task recovery machinery

Three independent mechanisms, easy to conflate:

- **Checkpoints (`checkpoints.py`)** — *recovery*, always on. A **shadow git
  repository** whose git-dir lives under `<project>/.aeve/checkpoints/git`, whose
  work-tree is the project, and whose index is private, so it never touches the
  user's own `.git`. A snapshot is taken before each tool batch and at task start;
  restore is itself undoable (it snapshots first and only deletes files by name
  from the recorded diff, never a wildcard clean). Exposed via `/undo` and
  `/checkpoints`. Falls back to per-file copies when git is absent.
- **Git auto-commit (`gitops.py`)** — *history*, opt-out. After a successful task,
  the files Aeve's own tools touched (and only those) are committed to the user's
  *own* repo, aider-style (`aeve: <task>` message, co-author trailer,
  `--no-verify`). Commit only — never push/reset/checkout — and it never raises.
  Exposed via `/commit`.
- **Resume journal (`thinking/run_state.py`)** — an interrupted task can be
  *resumed*, not restarted. A `<project>/.aeve/run_state.json` records the task,
  the decided approach, files already touched, and a tail of the tool log
  (state-summary resume, not transcript replay — replaying a half-poisoned
  transcript would resume the confusion). `/resume` rebuilds a seeded task and
  forces `DIRECT` so research isn't re-run.

`drift_guard.py` is a related but standalone prototype: an AST-based classifier
that decides whether an upstream change interferes with a pending edit by
dependency interlinking (not line overlap). It is not yet wired into the live
flow.

---

## 15. LLM layer, budget & tooling plumbing

### Resilient completion (`thinking/llm.py`)

`acompletion` (blocking) and `acomplete` (cancellable streaming) wrap
`litellm.acompletion` with **cross-model fallback**: a `fallback_chain` of
`[primary, router, thinking, flagship, editor]` reordered so models not on
cooldown come first. A rate-limit (429) puts a model on a timed cooldown and the
call continues down the chain; a transient error retries the next model; a real
bad-request/auth error is re-raised unchanged so a misconfig surfaces. The
streaming variant reassembles chunks so a Stop lands mid-generation instead of
after it, keeping the same `ModelResponse` shape the ReAct loops feed back in.

### Model tiers (`config.py`)

Four configurable tiers so mechanical calls don't pay flagship prices: `router`
(triage, memory selection, summaries, directive extraction), `thinking`
(research, planning, trade-offs, execution), `editor` (turning a described change
into SEARCH/REPLACE), and `flagship` (reserved for the hardest calls). Retrieval
embedders (`vector_model`, the "fast"/"accurate" semantic tiers) are separate.

### Tool schema & provider reshaping (`thinking/tool_schema.py`)

Tools are authored once as JSON (`thinking/tools_json/*.json`) and reshaped per
provider (`for_provider`) — OpenAI, Anthropic, Gemini, and DeepSeek disagree on
both the wire format and which JSON-Schema keywords they accept (Gemini's OpenAPI
subset rejects ~25 keywords; DeepSeek rejects >1 tool call per turn). Tools are
also **phase-filtered**: research gets only read tools + read-only shell;
execution gets everything. `PARALLEL_SAFE_TOOLS` marks the pure reads the
orchestrators may run concurrently.

### MCP schema deferral (`thinking/mcp_defer.py`)

Every advertised tool is re-serialised into every ReAct step, so a few MCP servers
can add 10–20k tokens of fixed prefix *per call*. Instead, Aeve advertises a
catalog — one `mcp_tool_search` meta-tool listing each MCP tool by name + short
summary — and *activates* full schemas only when the model searches for them.
Activation is monotonic (at most one cache miss per distinct search), direct calls
to un-advertised tools still work, and it only engages above a size threshold.

### Budget & cost (`thinking/budget.py`)

`RunBudget` reads the usage block every response carries, prices it by
longest-prefix model match, enforces cost/time ceilings, and provides
cancellation (`CancelToken`, `Cancelled`, `BudgetExceeded`). Its `phase(name)`
context manager is what times each stage, streams the start/end to the UI
timeline (with a settable per-phase `detail`), and records which phase *failed*
(distinct from the last phase, so "where did it die" survives a later
saving-phase). The step ceiling is enforced in the ReAct loops, not here.

---

## 16. Security & command policy (`security.py`)

A policy layer (explicitly *not* a sandbox — "real isolation needs a container").
Two invariants: classify **every** command in a shell line (so `echo hi; sudo rm
-rf /` isn't judged on `echo`), and check paths with `commonpath` on fully
resolved paths (so `/home/u/proj-private` isn't accepted under root
`/home/u/proj`).

`classify_command` returns `ALLOW` / `CONFIRM` / `DENY`, strictest-segment-wins,
with extensive anti-evasion: it unwraps `bash -c`, `env`, `sudo`, `find -exec`,
subshells, and function definitions and re-classifies the payload recursively.
`DENY` (root `rm -rf`, `mkfs`, fork bombs, `curl|sh`, power-off, writes to system
paths or sensitive files) is never approvable at any tier. `CONFIRM` (sudo,
package installs, `git push/reset`, command substitution, writes outside the
workspace) is gated by an auto-approval risk model (`workspace < machine < network
< destructive`) — a target-sensitive action whose paths all resolve inside the
project is downgraded to workspace-risk, and an unrecognised reason is never
downgraded. In the read-only research phase, anything that writes is hard-denied.

A **path sandbox** (`safe_join`, `is_within`, `PathSandbox`) resolves every
model-supplied path inside the allowed roots (treating absolute inputs as
root-relative and following symlinks), and **`redact`** scrubs private keys,
JWTs, DB passwords, vendor key prefixes, and long secret-named env values from
everything that gets logged or stored — on a copy, never mutating the executor's
real args.

---

## 17. Shell execution (`thinking/shell.py`)

Cross-platform command execution with incremental streaming, whole-tree kills,
output preserved on timeout, and background jobs. On Windows it discovers the best
available POSIX shell in preference order (full MSYS2 → Git Bash → WSL →
PowerShell → cmd) and runs it non-login with an explicit PATH. Crucially,
`prompt_environment_note` tells the model whether it's on a POSIX host and, if
not, to avoid `grep`/`ls`/`sed`/`&&` and use the built-in Python tools instead —
closing the gap where the shell was chosen in code but the prompt still assumed
POSIX. Output is kept in a head+tail ring buffer so both the command and its
trailing error survive truncation; a timeout kills the process tree and returns
whatever was captured.

`thinking/clarify.py` is the edit-confirmation backstop: mechanical, code-checkable
triggers (editing a test to make tests pass, touching sensitive infra/dependency
files, large deletions, changing a public signature) that raise a typed question
with a safe default, rather than relying on the model to self-report ambiguity.

---

## 18. UI event stream & frontend (`static/`)

The frontend is a static single-page app (`static/js/*`): `app.js` (shell),
`views/chat.js` (the conversation + phase strip), `timeline.js` (the live
action feed), plus settings, file-panel, memory, and login views. The timeline
renders the SSE event types: `PHASE` rows (a spinner while running, a duration
and expandable detail when done — this is where "Routing / Recalling /
Executing / Finding relevant code / Planning" appear), `TOOL_CALL`/`TOOL_RESULT`
rows ("Analyzed main.py", "Globbed"), `AGENT_THINKING` ("Thought"), the trade-off
matrix, and errors. Phase names map to friendly labels; the auto-retrieval, plan,
build-check, and completion stages each surface as their own labeled row so no
background work is invisible.

---

## 19. Configuration & storage layout

`config.py` (`ModelConfig`, loaded from `settings.json`) holds model tiers,
retrieval settings (`memory_retrieval`, `memory_full_scan_max`, semantic tier),
behaviour switches (`deliberation`, `plan_direct`, `build_selfcheck`,
`auto_approve`, `verify`, `git_auto_commit`, `learn_directives`, `active_set`,
`rate_limit_rpm`, `streaming`, `profiling`), projects, and API keys (encrypted at
rest via DPAPI on Windows / Fernet elsewhere; masked in any response over the
network).

**Global state — `~/.aeve/`:** the auth token, `ui_stream.jsonl`, `logs/aeve.log`
+ `logs/runs.jsonl` + `logs/perf-*.md`, the per-project code graph
(`graph_<key>.db`) and semantic cache (`semantic_<key>.npz`), the memory DB (when
no project is active), and the Node env.

**Per-project — `<project>/.aeve/`:** the memory DB (`aeve_memory.db`), the
checkpoint shadow-git, the resume journal (`run_state.json`), and artifacts
(implementation plans, walkthroughs). `AEVE_RULES.md` lives at the project root.

---

## 20. Notable current caveats

Documented honestly for future maintainers:

- The `node_fts` FTS5 table in the symbol graph is populated but never queried;
  its upkeep is best-effort (this was the source of a "contentless fts5 DELETE"
  crash that took the whole graph offline).
- `RunBudget.max_steps` is enforced in the ReAct loops, not in the budget module.
- `drift_guard.py` is a standalone Python-AST prototype, not yet integrated into
  the live edit flow.
- The resolved `IMPORTS` edge uses the importing file's first node as source (good
  enough for file-to-file PageRank, imprecise for call-graph reasoning); relation
  line numbers are not captured.
- The dominant end-to-end latency lever is the model endpoint (a free/slow
  provider dwarfs any harness cost); the harness minimises round-trips and context
  size but cannot make a slow model fast.

## 21. `aeve_flow` — deterministic graph-localized fixing (separate package)

A standalone package at `D:\Aeve\aeve_flow\`, deliberately **kept separate from
the engine core** (it needs more work before it earns a place in the hot path).
It is an *accelerator*: for the bug classes a code graph can see, it localizes
and fixes them deterministically — no model round-trips — and it **falls back to
the normal agent** on everything else. It only ever speeds a task up; it never
gates one. Import seam: `from aeve_flow import try_localize_and_fix`.

### 21.1 Thesis (and honest framing)

The turn cost of a ReAct run is dominated by *discovery/localization* (~8 of ~20
turns) plus edit-retry and verify loops. A deterministic graph eliminates the
discovery turns, and deterministic gated fixes remove the edit/verify loop for the
classes it covers. Grounded against Aeve's own discovery benchmark: **~3.3× fewer
turns (3 vs 10) and ~11.7× fewer tokens (4,836 vs 56,666)** on discovery — with
the caveat (from `aeve-market-positioning`) of a possibly ~9-point answer-quality
drop that is **unmeasured** and must be measured before trusting it end-to-end.
This is a *synthesis of proven ideas*, not a novel mechanism: graph localization
(Aider repo-map, Serena, Codebase-Memory), structural multi-language search+rewrite
(ast-grep, Semgrep), code-property-graph bug queries (CodeQL, Joern), and
oracle-in-the-loop repair (the APR field: RepairAgent, PatchAgent, SHERLOC). The
edge, if any, is packaging: overlay + big/small split + multi-oracle routing +
validated fallback as one gated system, shipped as a component.

### 21.2 Pipeline

```
tree-sitter / stdlib-ast ─▶ hierarchical graph ─▶ overlay(big-model intent)
        │  (build_graph_safe: fallback signal + coverage)      │
        └── untrustworthy? ─▶ FALL BACK to normal agent        ├─ OK               ─▶ no work
                                                               ├─ VALUE_DIVERGENCE ─▶ deterministic gated fix (no model)
                                                               ├─ MISSING          ─▶ generate (small model), gated
                                                               └─ UNCHECKABLE      ─▶ runtime oracle (test / sanitizer)
```

### 21.3 Modules

- `cpg_ts.py` + `lang_map.json` — **generic tree-sitter frontend**. `lang_map.json`
  maps tree-sitter node types → canonical concepts (function/if/loop/compare/call/
  return/assign) per language; the extractor is generic, so a new language is a
  config entry, not code. Ships **7 languages** (c, cpp, python, javascript, go,
  java, rust). Byte-precise spans (unicode-correct edits). `build_graph_safe()`
  returns `(graph, ok, reason, coverage)` — `ok=False` ⇒ fall back.
- `cpg.py` — Python frontend on the stdlib `ast` (exact, zero deps). Defines the
  hierarchical graph: `Block` (scopes: module/function/class, nested + variable
  nodes) containing `Construct` nodes, every node **path-addressed**
  (`module/f/if@41/cond`) with scope, so an expectation can be scoped to one
  function. `outline()` is the text projection the model is shown.
- `canon.py` — `Construct`: the canonical, language-neutral node. Leaf values kept
  **verbatim** (`7` stays `7`); carries line/col + byte spans + path + scope.
- `intent.py` — the JSON the **big model** fills: `expectations`, each a
  `(match, expect)` pair. `match` locates a construct (scope/path/left/op/callee);
  `expect` states the required value (op / right operand / call arg). Values are
  decided from the requirement/domain, **not copied from the (buggy) code**.
- `overlap.py` — overlays intent onto the graph → per-expectation verdict:
  `OK` / `VALUE_DIVERGENCE` (value the graph can see) / `MISSING` (construct absent)
  / `UNCHECKABLE` (graph can't settle it → runtime).
- `safe_edit.py` — **the safety spine**. `safe_apply` (Python, re-parse + structure
  signature), `safe_apply_c` (tree-sitter, *error-delta* — reject only if the edit
  adds NEW parse errors, since real files carry benign macro quirks), `safe_insert`
  (generated code: parse + exactly-N-statements + no new defs), `corrected_text_for`
  (deterministic value/operator fix, no model). Span-precise, validate-then-keep,
  structure-preserving; **never corrupts a file** — worst case is a rejected edit.
- `extend_map.py` — grows `lang_map.json` from real misses, but **validated**: a
  proposed mapping is committed only if it recognizes a new construct on the
  triggering example; hallucinated mappings are refused.
- `llm.py` + `flow.py` — pluggable **big/small model split** (MockLLM, Ollama/
  OpenAI-compatible). Big model plans; small model (e.g. Qwen2.5-Coder-1.5B) writes
  snippets for `MISSING`. Fix tasks run **in series, one fresh call each** (a local
  model can't take concurrent generations).
- `adapter.py` — `try_localize_and_fix(source, lang, intent) -> FlowResult | None`.
  The Aeve seam: applies deterministic value-fixes (gated), reports `missing` and
  `needs_runtime`, and returns `fell_back=True` on anything untrustworthy. Never
  raises.

### 21.4 Multi-oracle routing (the key design point)

Different bug classes need different detectors; the graph is not the only oracle:

| bug class | detector | in aeve_flow |
|---|---|---|
| structural / interface (missing call, wrong callee) | overlay, static | ✅ localized + (generate) |
| value the intent pins (wrong operator/constant) | overlay, static | ✅ localized + deterministic fix |
| value/logic the intent didn't pin (off-by-one, wrong boundary) | **runtime test** | routed to `needs_runtime` |
| memory / lifetime / UB (use-after-free, overflow, leak) | **sanitizer** (ASan/UBSan) | overlay is blind by design → sanitizer localizes |

The overlay catches divergence of *shape* and of *pinned values*; a wrong value
inside a structurally-correct node is invisible unless the intent independently
carried the correct value (and if it did, the big model already knew the answer).
So value/logic falls to the test and memory/UB falls to the sanitizer — that
routing is deliberate, not a gap.

### 21.5 Verified on real code (not toys)

- `keon/algorithms binary_search.py` (MIT): seeded off-by-one (`<=`→`<`) — overlay
  localizes, deterministic fix restores it, an exhaustive runtime oracle flips
  FAIL→PASS. Zero model.
- Missing-call fixture: overlay reports `MISSING`; the **live 1.5B** generated the
  correct `send_email(user.email, ...)` from a contract, gated by parse + a spy
  oracle. A wrong-recipient generation clears the structural gate but the oracle
  reverts it (safety net proven).
- C: `array_sum` heap overflow (`i<=n`) — overlay fixes it, ASan confirms clean
  after; `uaf` use-after-free — overlay stays green (blind), **ASan** catches it.
- CPython `Python/ceval.c` (3,819 lines): tree-sitter parses it near-clean (3 ERROR
  nodes / 24k), extracting 115 functions / 382 comparisons / 967 calls. An injected
  inverted NULL-check (`==`→`!=`) is **detected + fixed statically, no CPython
  build**. Honest ceiling: **112 of 967 "calls" are refcount macros** (`Py_INCREF`/
  `Py_DECREF`) the overlay sees as opaque — refcount-balance and macro-hidden
  dispatch need runtime (a CPython + ASan/refleak build), routed via fallback.

### 21.6 Status, integration, and open work

Standalone package, **39 tests** (core stdlib-only; `tree-sitter-language-pack` for
non-Python, `httpx` for local models). The old `Aeve_Flow/` testbed is superseded
by the lowercase `aeve_flow/` package.

Integration is *staged, not wired*: `core.py`'s ReAct loops do not yet call the
seam. To adopt it, call `try_localize_and_fix` before/inside the execution phase
and treat `fell_back` as "proceed normally." Open work, in order of leverage:
1. **Internalize the loops** — run edit→re-parse→retry and (bounded) test-retry
   *inside one tool call* so covered fixes cost 1 orchestrator turn, not N.
2. **Wire the seam** into the execution loop behind the fallback.
3. **Sanitizer→fix loop** for the memory class (compile + ASan inside the loop;
   needs a build; expensive in wall-clock, still 1 turn if internalized).
4. **Measure the answer-quality delta** (the unmeasured ~9-pt risk) before trusting.
5. **Grow `lang_map.json`** coverage via the validated extend-tool; add languages.

---

*This document reflects the architecture as of the current codebase. The engine
spine is `core.py`; the two ReAct loops are `thinking/orchestrator.py` and
`thinking/output_orchestrator.py`; the tool layer is `thinking/executor.py`; code
intelligence is `aeve_graph/` + `thinking/semantic_index.py`; memory is
`memory/`; and the server is `aeve_server.py`. The `aeve_flow/` package (§21) is
a separate, not-yet-wired deterministic-fixing accelerator with its own fallback.*
