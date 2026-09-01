# Aeve — deep review & fix list (2026-08-20)

Review of the recent Aeve changes (new tool layer, blackboard multi-agent run,
memory FTS5 prefilter) plus the `aeve_flow` package. Findings are grounded in the
actual code (live `thinking/executor.py`, `orchestrator.py`, `output_orchestrator.py`,
`core.py`, `memory/*`), verified with three parallel review agents + direct reads.
Severity: **P0 broken/no-op**, **P1 broken tool / silent data loss**, **P2 correctness/leak**,
**P3 cleanup**. Nothing was changed — this is the fix list for the next session.

---

## P0 — the multi-agent system produces no code (highest priority)

**1. Spawned subagents cannot write files.**
`_execute_invoke_subagent` spawns each subagent as `ThinkingOrchestrator(allow_sub_agents=False)`
(`thinking/executor.py:1341`) and calls `.process_task()` — the **research phase**:
- `orchestrator.py:366` hard-codes "You are currently in the research phase."
- `orchestrator.py:418-420` selects tools with `phase="research"`; `:533` runs every tool `read_only=True`.
- Phase filter strips all mutating tools: `tool_schema.py:140-141`, `tool_registry.py:259`.
  Excluded writers: `write_file` (`executor.py:827`), `aeve_write` (`:851`), `aeve_edit` (`:882`),
  `patch` (`:2108`), `aeve_flow` (`:2129`).
- `orchestrator.py:627-675`: every return path yields a `ThinkingResult(decision_summary=<text>)`;
  it never enters an execution phase and never writes. `OutputOrchestrator` (the write phase) is
  instantiated only at `core.py:89` and is unreachable from a subagent.

`thinking/prompts_json/map_reduce_workflow.json:4` labels the `invoke_subagent` step
"Execution Phase" and tells subagents to "Create jwt_utils.py" / "Rewrite endpoints" — which they
structurally cannot do. **The whole map-reduce codegen path compiles, dispatches, and reports
success while writing zero files.**
**Fix:** spawn subagents through the execution/`OutputOrchestrator` phase, or grant the subagent
orchestrator the mutating tool set. Without this, the entire turn-reduction multi-agent play is inert.

**2. Auto-verify is theater on top of the no-op.**
`executor.py:1400` runs `mypy .` on the whole repo after the DAG. Since subagents wrote nothing,
it type-checks pre-existing state (and on an untyped repo returns many unrelated errors → false
"conflict"). Also fragile: `mypy` may not be installed/configured; the surrounding `try/except`
silently swallows failures.

---

## P1 — broken tools / silent data loss

**3. `aeve_skeleton` fails on every call.** `executor.py:1260` calls `_ensure_absolute(path)` — a
function defined **nowhere** in the tree (leftover of the failed patch; cf. `fix_syntax.py`). The
call is before the `try`, so every invocation returns `name '_ensure_absolute' is not defined`.
The same undefined helper also bricks `view_image` (`executor.py:1473`).
**Fix:** use `resolve_path` like the other read tools.

**4. `aeve_read` batch mode fails every call.** The schema (`tools_json/aeve_read.json`) says
"You MUST provide multiple comma-separated paths for batch reading", but the handler
(`executor.py:757`) never splits on commas — it does one `open()`, so a batch call fails with
`No such file: main.py, utils.py`. The description commands a usage that always fails.
**Fix:** implement the comma-split in the handler, or remove the batch instruction from the schema.

**5. The >1000-char auto-pointer defeats the full-body tools.** `executor.py:451` replaces any tool
output >1000 chars (except blackboard/subagent/ask_user) with a 200-char preview + a blackboard
key. This silently truncates a legitimate `aeve_read` symbol body or a multi-result `find_symbol`
— the exact tools whose job is to return the full content.
**Fix:** exempt `aeve_read`/`find_symbol` from the auto-pointer, or raise their cap.

**6. Memory silently returns nothing in `vector` mode.** `memory/pipeline.py:484` passes
`exclude_conversation_after` to `_recall`, but `search()` (`:453`) has no such parameter →
guaranteed `NameError`, swallowed by the `except` at `:516` → `search()` returns `[]` (no memories)
on every call. Conditional: only when `memory_retrieval="vector"` (default `select` returns at
`:469` and dodges it).
**Fix:** add `exclude_conversation_after` to `search()` and thread it through, or drop the arg at the call site.

---

## P2 — correctness / leaks

**7. Blackboard + subagent state are module globals shared across all tasks.**
`executor.py:1292` `BLACKBOARD_STORE = {}` and `:1323` `SUBAGENT_MEMORIES = {}` are module-level
globals — shared across every conversation/run, never cleared → cross-run data bleed and unbounded
growth. **Fix:** scope per run/conversation (a `ContextVar` or per-task object), clear on run end.

**8. `asyncio.gather` has no `return_exceptions`.** `executor.py:1382` — if one subagent in a layer
raises, `gather` propagates and the whole layer's results are lost. **Fix:** `return_exceptions=True`
and handle per-agent failures.

**9. Data contracts are soft-only.** The DAG orders dependents after producers, but nothing checks
the producer actually **wrote** its promised blackboard key before dependents read it. A forgotten
write → dependent reads an empty key → hallucinated interface. **Fix:** hard gate — a dependent
starts only if its declared upstream key(s) are non-empty; else mark failed.

**10. `find_symbol` ignores its `dir` param.** `_find_symbol_sync` (`executor.py:1650`) never uses
`root`; `:1652` calls `_graph()` → workspace graph, so `dir=/other/path` returns workspace results
(and redundantly builds a second graph). Dedup key omits `dir` (`:1951`). `_semantic_symbol_sync`
(`:1741`) keys its embedding cache by `root` but pulls nodes from the workspace graph → cache/content
mismatch. **Fix:** pass `_graph(root)`; add `dir` to the dedup key.

**11. `find_symbol` `kind` filter can false-negative.** `executor.py:1656` uses `kind LIKE '%kind%'`
against tree-sitter tag vocabulary; a language whose tags label methods as `function` makes
`kind="method"` exclude real matches → false "not found".

**12. Memory degrades to FTS-only silently.** `select.py:207` runs the semantic net only if the
embedder is available; when `sentence-transformers`/`numpy` is absent, FTS5 becomes the sole recall
net and hard-excludes every memory sharing no keyword — with no warning. `semantic_prefilter.py:245`
also returns `None` (semantic off) above 20k memories, silently.

**13. No junk suppression against the scale-test entries.** ~1000 `generic-maintenance-task-*`
entries are in the store. On vague/vocabulary-overlapping queries they match at near-identical BM25
and the `LIMIT 150` (`sqlite_store.py:772,787`) returns junk rows, starving the pool of real
memories; the empty-fused newest-fallback (`select.py:239-244`) returns the newest 150 — which is
the junk. **Fix:** purge the entries (see P3-16); optionally add a source/tag filter.

**14. Vector cache busts on every insert.** `select.py:221` fetches the whole scoped corpus and
re-embeds on a cache miss; the id-set signature (`semantic_prefilter.py:161-172`) changes on every
insert → full re-embed of the corpus after each new memory (latency spike in the >800-entry regime).

---

## P3 — cleanup / low

**15. Delete the abandoned patch artifacts.** `executor.py` (LIVE, 95KB) is canonical and complete —
`core.py` and both orchestrators import it, all five new handlers are fully implemented there, and it
is *ahead* of `executor_patched.py`. `executor_patched.py` (152KB) is uncompilable
(IndentationError:37, duplicate defs), referenced by **nothing**. Safe to delete once confirmed:
`executor_patched.py`, `executor.py.orig`, `executor.py.rej`, and the matching `_patched`/`.orig`/`.rej`
sets for `lsp_client`, `mcp_client`, `orchestrator`, `patch_tool`, `prompts`, `rules_parser`, `tools`,
`tradeoff`, plus `fix_syntax.py`. (These are the "loose ends" — but they are dead weight, not a
half-wired live file.)

**16. Purge memory pollution.** ~1000 `generic-maintenance-task-*.md` entries from the scale test are
in the memory store. Retention won't remove them (`DEFAULT_MAX_ENTRIES=5000`, prunes oldest-first, so
the newest junk is the last to go). Delete them explicitly.

**17. `aeve_skeleton` is lossy (once #3 is fixed).** `executor.py:1275` drops nested classes and
functions inside `if/try/with`; `:1278,1282` signatures drop `*args`/`**kwargs`/kwonly/positional-only/
defaults and omit decorators; the schema (`aeve_skeleton.json`) promises docstrings it never emits.

**18. `aeve_read` no-marker returns `""` on sparse/unparseable files.** `executor.py:772` returns
`_symbol_map(...)`, which is empty when a file has <3 symbols or fails to parse (`:595,607,612`) — a
blank tool result, no error, no whole-file fallback. `_guess_lang` (`:648`) defaults unknown
extensions to `python`.

**19. `file_history.py` connection storm.** `:38,43` — `record_change` calls `_init_db()` (connect +
2 DDL + commit) **and** opens a second connection on every call; `sync_project` calls it per file
(`:122-129`). Add a composite `(filepath, timestamp)` index; reuse one connection.

**20. `pipeline.py:606` N+1** — `_build_context_string` loops `get_entry(cid)` with a fresh connection
per id; a batch `get_entries()` exists but isn't used.

**21. Stale `__pycache__`** with both 3.12 and 3.14 `.pyc`.

**22. VERIFY (not a bug): `memory/db.py`.** `sqlite_store.py:7` imports `from memory.db import connect`
(used 14×) but the file wasn't in what I staged. Almost certainly a staging omission (the app couldn't
boot otherwise) — just confirm it exists in the real repo.

---

## Design notes — blackboard / turn reduction (honest read)

- A subagent DAG reduces **wall-clock** (parallel) and **per-agent context size**, but **not total
  tokens/turns** — each subagent runs its own full ReAct loop, so summed compute usually goes *up*.
  It's a latency + context-isolation play (right for a free/local-model setup), not a token-cost win.
  Frame the goal as "fewer orchestrator turns + smaller contexts," not "fewer turns overall."
- Keep the verify→fix loop **inside** the subagent (self-correct on `check_syntax` before returning),
  not bounced through the orchestrator via `send_message` — otherwise the orchestrator becomes a
  correction router and every fix round is an orchestrator turn.
- The real token/turn win is the **localization tools** (`find_symbol`, `aeve_read`, `aeve_skeleton`)
  — they kill discovery/read turns. But 2 of 3 are currently broken (P1-#3, #4); fix those first, they
  are higher ROI than the DAG.

## `aeve_flow` package (context)

Separate, done this session: `D:\Aeve\aeve_flow\` (importable package, 39 tests, seam
`try_localize_and_fix`), documented in `ARCHITECTURE.md` §21 and the project doc
`aeve-flow-package-2026-08-20.md`. Not wired into `core.py` yet (deliberate).

## Suggested fix order

1. **P0-#1** — make subagents run the execution phase (write-capable). Without it the multi-agent
   system is a no-op; everything else in the DAG is moot.
2. **P1** — `aeve_skeleton` (`_ensure_absolute`), `aeve_read` batch (or schema), the auto-pointer
   truncation, the memory `NameError`. These are broken tools / silent data loss, quick fixes.
3. **P2** — scope the blackboard/subagent globals, `gather(return_exceptions=True)`, contract gate,
   `find_symbol` `dir`.
4. **P3** — delete dead `_patched`/`.orig`/`.rej` files, purge the junk memory entries.

## Notes for the next session

- Session runs in the cloud; edit device files via the bridge (`device_commit_files` writes;
  `device_stage_files` reads). The local Linux VM / `device_bash` was **down** this session and
  cannot delete files anyway — deletions (dead files, junk memory) must be run by you or via a script
  you run.
- `D:\Aeve` root is full of **benchmark fixtures that look like trash** (`ceval.c`, `cpython_*.c`,
  `frame.py`, `massive_*.py`, `stress_target*`, `identical_target.py`, `connectionpool.py`,
  `*.txt`/`payload*.json`/`patch*` inputs). Do **not** delete blindly. `D:\Aeve\clean_aeve.bat`
  (staged) removes only game files + caches.
