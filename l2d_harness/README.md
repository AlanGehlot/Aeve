# 2026-09-03, second round — read `aeve-file-first-pass2-2026-09-03.md`

Pass 2 is now FILE-FIRST with a token budget (`P2_BUDGET_TOK`, default 4000
per case), the answer schema is `{"bugs": [...]}`, round 1 runs only for
unconfirmed cases and looks deeper at the same files first, strong facts are
printed in the tree map (`TREE_FACTS`, default 8 per case), and
`tsgraph.window` gives the structural neighbourhood of a hot line. This run's
prompts and replies are `prompts\*_f3*.txt` / `replies\*_f3*_reply.json`;
`replies\score_f3.txt` is the scorer's output (20/20 after round 1).

Round 1 is built with `assemble.p2_prompt(ext, pools, r1, unconfirmed, seen,
1, path, prev=r0_reply)` -- `seen` is the dict round 0 filled -- and a round-1
answer replaces round 0 only when confirmed (see `prompts_p2_f3_final.json`).

# L2D harness — the files that only ever existed in the cloud session

Everything here is a NEW file. **Nothing in `D:\Aeve` was overwritten.** The
engine files this session changed are in `engine_changed/` for you to diff, not
applied.

Read `claude/aeve-PIPELINE.md` and `claude/aeve-what-it-misses.md` in the project
first — this is just the code those docs describe.

---

## Where things go

| file | goes to | note |
|---|---|---|
| `expand.py` | `D:\Aeve\thinking\expand.py` | **new module, nothing to merge** |
| `drive.py` `stage_b.py` `meta.py` `assemble.py` `scout.py` | keep them here | the harness; they import the engine by path |
| `hide.py` | keep here | Windows replacement for `hide.sh` |
| `inject_bugs.py` | keep here | the 20 bugs — gold source of truth |
| `regen_key.py` | keep here | rebuilds `key.json` / `key_lines.json` on your disk |
| `cases50.json` `all20.json` | keep here | the 20 reports; `file`/`qname` deliberately `__UNKNOWN__` |
| `replies/` | keep here | every model answer from the runs the docs cite |
| `engine_changed/` | **diff, do not copy** | see below |

The harness prepends the engine to `sys.path`. On Windows the paths in
`stage_b.py` / `meta.py` (`W = "/home/claude/work"`) must become
`D:\Aeve\thinking` — that is the only edit needed, and note the layout differs:
the container had `rig.py`/`cpg.py`/`tsgraph.py` one level up from
`web_locator.py`/`filesel.py`, whereas on disk they are all in `thinking\`.

---

## FIRST THING TO RUN

```
python regen_key.py D:\L2D
```

The line numbers shipped in `key_lines.json` were computed against a different
checkout. This recomputes them against your tree and tells you, per bug, whether
the replacement string is present at all (if a bug reports NOT FOUND, it is not
actually injected) and whether it is ambiguous.

**6 of 20 replacement strings are not unique in their file** (bugs 2, 6, 7, 9,
19, 20). Scoring counts a hit within ±1 of *any* match, which is generous to the
pipeline. Say so whenever you quote a line score.

---

## `engine_changed/` — what actually changed, so you can merge deliberately

Container sizes differ from yours in both directions, so **some of these may be
behind your disk copies.** Diff before taking anything.

- **`rig.py`** — deleted the block that assigned `expand_terms` over
  `web_locator._expand_terms` at import time, and replaced it with
  `import expand` + `_configure_expand()` called from `run()`. That monkeypatch
  meant expansion was decided by import order: anything importing `web_locator`
  without importing `rig` silently got a stub that returns its input, with no
  warning.
- **`web_locator.py`** — `_expand_terms` is now a four-line delegate to
  `expand.expand_terms`.
- **`cpg.py`, `tsgraph.py`** — `entry` rows for module-level bindings, so
  `cpg.tree` prints a data table's KEYS
  (`python_grammar #60 {type_map, struct_def, ...}`) instead of a bare name.
  This is what took the tree pass from 15/20 to 19/20.
- **`hybrid.py`** — `func_source` made polyglot (was `ast`-only, so non-Python
  candidates reached pass 2 with headers and no source).

---

## Running it

```bat
set L2D_REPO=D:\L2D

python scout.py folders all20.json prompts_g1.txt
python hide.py hide %L2D_REPO%
  :: model call on prompts_g1.txt -> prompts_g1_reply.json
python hide.py show

python scout.py files all20.json prompts_g1_reply.json prompts_g2.txt
python hide.py hide %L2D_REPO%
  :: model call -> prompts_g2_reply.json
python hide.py show
python scout.py apply all20.json prompts_g2_reply.json prompts_g1_reply.json

set SWE_KEEP_DIRS=1
set SWE_STAGE=c0
python drive.py                    :: local pass A, produces `bridge`

  :: bridge prompt (shared vocabulary printed ONCE), model call, then:
python -c "import assemble,json; assemble.bridge_admit(assemble.load('c0'), json.load(open('prompts_bridge_reply.json')))"

set SWE_LLM=1
set SWE_EXPAND=1
set SWE_EXPAND_SYN=0
set SWE_STAGE=c
python drive.py                    :: local pass B
python meta.py

  :: tree_prompt -> hide -> model -> show -> p2_prompt -> hide -> model -> show
```

**Never hide the corpus while `drive.py` is running.** `filesel.walk_source`
returns 0 files, every dictionary comes back empty, and the run looks like a
finding rather than a mistake. That produced three wrong conclusions in one
session.

---

## The two knobs that matter

`expand.CONFIG["syn"]` — what happens to a WordNet synonym:

| mode | behaviour | sum of target ranks (lower better) |
|---|---|---|
| 0 | discarded (**default**) | **326** |
| 1 | added as the bare word | 513 |
| 2 | spent in the dictionary → identifiers | 333 |

Mode 1 is worse than no expansion at all (baseline 495). Set via `SWE_EXPAND_SYN`.

`SCOUT_ONE_SHOT_TOKENS` — collapse the two-step scout into one full listing below
a token budget. Implemented, **defaults to 0 (off)** because it measured worse:
14/20 gate against 20/20, and 4/20 first guess against 7/20.

---

## Known-unverified

The determinism fix. Two runs of identical code and config produced different
400-candidate orders (set iteration over strings under randomised hashing).
`expand._keys()` is now ordered and `drive.py` pins `PYTHONHASHSEED=0`, but this
was **not** audited across `c2e_web`/`rig` and no repeat run has confirmed it.

**Run one config twice and diff the pools before trusting any comparison** —
including the mode-0 vs mode-2 numbers above, which differ by less than the
noise floor.
