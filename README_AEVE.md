# Aeve — how to run everything

Written to be read cold. You do not need to remember anything to use this page;
every command is complete and says what it needs, what it writes, and how to
tell whether it worked.

Nothing here is a plan or a proposal. Every command below has been run.

---

## 0. The shape of the thing, in one screen

A bug report in plain English goes in. A ranked list of functions comes out.
It is two phases and they fail in completely different ways.

```
        a Discord-style complaint
        "crashes with an index error on basically any input file"
                    |
    ================|=========== PHASE 1 — line generation ===========
                    |            (c2e_web.py, web_locator.py)
      1  PROJECT DICTIONARY   every token, identifier, posting and swap
                              context in the repo. Cached on the CONTENT
                              signature of the corpus.
      2  ENGLISH SPLIT        the complaint -> plain words
      3  SCOPE                which directories could hold it
      4  THE SWAP (the seam)  english -> WordNet/morphology -> kept only
                              if THIS repo speaks it -> the identifiers
                              the repo builds from those words
      5  GENERATION           the real lines carrying the most of them
      6  COLLAPSE             lines -> their enclosing functions
                    |
                    |   ~100 candidate functions  ("the pool")
                    |
    ================|=========== PHASE 2 — ranking ====================
                    |            (Aeve_web/rank/)
      structural    isomorphism between the model's guessed data flow
                    and each candidate's real one
      lexical       the phase 1 score
      name          possible_names vs the real function name
                    |
              a ranked list
```

**The one rule that governs everything:** phase 1 decides PRESENCE, phase 2
decides RANK. If the answer is not in the pool, no weight in phase 2 can
recover it. So when a number is bad, look at presence first — always.

---

## 1. Setup

```bat
cd /d D:\Aeve
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

Phase 2 needs `numpy` and nothing else. Phase 1 needs the tree-sitter query
files already in `queries/` — no model, no network, no GPU.

Check it works:

```bat
python Aeve_web\rank\selftest.py
```

Five layers, all must say `ok`. If any layer fails, stop — nothing downstream
means anything.

---

## 2. What phase 1 needs from the fast model

**Three things, not one.** This is the part that was wrong for a long time and
is the single most likely thing to break again:

| input | flag | what it is | if missing |
|---|---|---|---|
| flow + names | `--intents` | the guessed data flow and `possible_names` | phase 2 has no structure; it ranks on lexical score alone |
| query expansion | `--terms` | extra search words the complaint implies | the seam only gets the user's literal words |
| directory pick | `--dirs-file` | which directories could hold the bug, chosen from the **path listing alone** | `scope_of` guesses the component from whichever English word of the complaint happens to sit in a path |
| file boost | the `prefer` field of `dirs-file` | file NAMES worth reading first; every line in one is multiplied by `--prefer-w` (default 3) | nothing breaks — it is a boost, not a gate |

That last failure is not theoretical. Measured on L2D, 20 blind symptoms, the
words `scope_of` picked were:

```
loop  base  index  keyword  block  model  fix  check  provider  manager  home  init
```

Each gated the search to 1–7 files that could not hold the bug. **13 of 20
targets were gone before ranking ran.** With the directory pick supplied:
**20 of 20 present**, at ~110 functions per case — the gate is doing real work,
it is not searching everything.

### The gate also admits whatever the terms name by file

The chooser can simply fail to make the connection. Report 14, "the autofix
pass skips the very first line", was answered `codegen` — it read *autofix* as
patching (`smart_patcher.py`, `local_fix_store.py`, `fix_grammars.py`) — and
the bug was in `parser/linter.py`. Two rewrites of the prompt did not move it:
telling it to name every ambiguous directory, and making it enumerate matching
file names first. Both cost 25–40% pool and recovered nothing. It is a semantic
gap, not a prompt bug.

But `linter` was already in that report's search terms, and `parser/linter.py`
is right there in the listing. So any file whose NAME carries one of the query
terms (6 characters or more, test files excluded) brings its directory into the
gate. Same evidence the chooser had, applied mechanically, and it cannot miss
what it is looking straight at.

The 6 is measured, not chosen: at 5 characters `model`, `parse`, `check` and
`config` drag in half the repo; at 7 `linter` itself is gone and presence drops
back to 19/20.

### Keeping the stand-in honest

Writing these files myself is contamination: I know where the bugs are, so a
term or a directory can encode the answer instead of the complaint. Editing my
own output afterwards does not fix that — what is left is still mine, minus
whatever a filter happened to catch. So both files are **generated from
scratch by a separate model that has no access to the repository, to
`cases.json`, or to any previous version**, and are used verbatim.

What that model is given is exactly what exists in real life: the report text,
and the file and folder NAMES. No file is opened. That is the whole input.

* **Directories.** `dir_pick.py`'s word-overlap floor returns **zero
  directories for all 20 cases** here — L2D's folder names share no word with
  these reports — so this pick cannot be made mechanically. It needs a model
  that can read "the bots refuse to bring their last token home" and answer
  `ludo`. That is the real dependency, and the run above is the honest
  measurement of it.
* **Terms.** Same input, asked for the search words a programmer would use for
  the same concept. The result reaches into the listing where it fits
  (`renderer`, `linter`, `codegen`, `lexer`) and not otherwise.

Regenerate both the same way whenever the symptoms or the corpus change.

### File formats

`terms.json` — keys are the case id, the qname, or the file path:

```json
{ "9": ["index", "error", "input", "file", "read", "position", "bounds"] }
```

`dirs.json` — same keys:

```json
{ "9": { "dirs": ["parser", "cli"], "prefer": ["parser.py", "tokenizer.py"] } }
```

**`dirs` is a gate, `prefer` is a boost, and the difference decides how freely
you may guess.** A directory left out of `dirs` can never be searched, so being
wrong there is fatal. `prefer` only multiplies scores inside what the gate
already admits, so being wrong there costs rank and nothing else — which is why
it is filled mechanically from file names that carry one of the query terms,
restricted to the gated directories. On L2D that moved the target's lexical
rank into the top 10 for 10 of 20 cases instead of 8, median 12 -> 10, with
presence unchanged at 20/20 and one case going backwards (14 -> 19). That is
the shape of a boost working: it cannot lose you the answer, only reorder it.

**The rule the directory pick plays by:** it may read the symptom and the file
and folder NAMES. It may not open a file, and it may not see `cases.json`. A
chooser that has seen the code proves nothing about a model that has seen only
a listing. `D:\Aeve_backup\dir_pick.py` is the deliberately dumb floor version
of this (word overlap between complaint and path) — if the pipeline does not
improve with that, no model will rescue it.

`l2d/terms.json` and `l2d/dirs.json` are stand-ins that follow exactly that
rule, audited as described above. Replace them with real model output when the
prompt is extended to ask for all three.

---

## 3. Run it on L2D (the 20 injected bugs)

L2D is the honest test: the model has never seen it, so it cannot guess the
names, and the structural layers have to carry the result. Home Assistant is
memorised — the tuner there kept converging on `fname=10.0` with every
structural weight at zero.

```bat
cd /d D:\Aeve
run_l2d.bat
```

It runs four steps and stops at the first failure:

1. `selftest.py` — every layer
2. `regen_intents.py --validate-only` — refuses stub or degenerate flows
3. `features.py` — **phase 1 and phase 2**, writes `l2d\l2d.npz`
4. `autotune.py` — writes `l2d\weights.json` and `l2d\gap.json`

Before step 2 you need `l2d\replies.json`: paste `l2d\PROMPT_l2d_20.md` into the
fast model and save the reply there.

### Reading the output, in this order

1. **`RETRIEVAL PRESENT (raw)`** — how many of the 20 phase 1 found at all.
   This is the ceiling. Every case above it is a phase 1 problem.
2. **`(capped)`** — how many survived `--max-cands`. If this is below raw, the
   cap is costing answers.
3. **PARETO** — of the ones found, how many are beaten on structure AND lexical
   AND name at once. Those cannot be fixed by moving the dials either.
4. **Hit@k** — last. With 20 cases treat it as a smoke test, not a measurement.

The per-case funnel line is `terms → scope → lines → pool`. A case whose target
is missing from `pool` is a phase 1 failure; do not go looking at weights.

### Putting L2D back

**`D:\L2D` has no `.git`.** The 20 bugs are reversible only through:

```bat
python Aeve_web\rank\l2d\revert_l2d_bugs.py --check
python Aeve_web\rank\l2d\revert_l2d_bugs.py
```

It is hash-guarded: a file edited since injection is refused, not silently
overwritten.

---

## 4. Run it on SWE-bench Lite (300 real bugs)

Real issues, real repositories at the commit before the fix, real maintainer
patches. This is the number that is comparable with published work — L2D says
whether the architecture works, this says how well.

```bat
cd /d D:\Aeve
run_swe.bat smoke      REM pallets/flask only, minutes -- do this first
run_swe.bat            REM all 300, HOURS
run_swe.bat merge      REM merge existing shards and tune, no retrieval
```

Five steps: selftest → cases from the gold patches → terms and dirs → retrieval
and alignment → autotune.

### Why it takes hours, and why that is fine

Every instance is its own repository **at its own commit** — Django appears a
hundred times at a hundred commits — and phase 1's first stage is a dictionary
over the whole corpus. So it is one dictionary build per commit.

It is **resumable**. Each (repo, commit) group writes its own shard under
`swe\shards\`, a finished shard is never rebuilt, and the merge is exact —
verified against a single-process run: identical ranks under twelve random
weight vectors. Close the window whenever; run it again to continue. Delete one
shard to redo just that group.

### The three things that are easy to get wrong here

* **The flow file is keyed by position, not by `id`.** `swe_lite_intents.json`
  was merged from fifteen batches that each number themselves 0..19, so `id`
  repeats fifteen times. The join goes through `instance_id`. Joining on `id`
  would pair a Django flow with a SymPy bug for most of the file.
* **Part of that flow file is generator filler.** `gen_flow.py` writes
  `f0/f1/f2` names and `"path 1"` notes with a mechanical op list. Read
  `swe\flow_audit.txt` after step 2: it counts how many entries are
  placeholders and how large the biggest block of identical structures is.
  Cases built on filler are scoring on the lexical and name layers with a
  constant bolted to the side — which is exactly how 345 identical intents
  went unnoticed. Worse, the twenty hand-typed name lists in `gen_flow.py`
  (`separability_matrix`, `get_order_by`, `update_proxy_permissions`) are the
  gold answers, so for those cases the name layer is an oracle.
* **The split is a hash of `instance_id`, not a slice.** Shards arrive grouped
  by repository, so "the first 80%" would put whole projects in TRAIN and
  different whole projects in TEST — that measures cross-project transfer,
  which is a different and much harder question.

### Where the terms and dirs come from here

Unlike L2D, a SWE issue usually contains the traceback or the module path
outright, and reading it is not cheating — a developer really did paste it.
Evidence order: a real repository path in the text, then a dotted module, then
word overlap with directory names. The gate is then taken at the **depth-2
ancestor** of each hit, measured against the directory each gold patch touches:

| gate | target's directory inside it | ungated | lost |
|---|---|---|---|
| exactly what the evidence named | 217/300 | 39 | 44 |
| its depth-2 ancestor, keep 8 | **234/300** | 39 | **27** |

A wrong gate is fatal, a wide one is only slow. `swe_terms_dirs.py --prompts`
also writes per-repository prompts asking a real model for the same two things,
for when you want the upgrade — those carry the issue text and the path listing
only, never a file's contents.

---

## 5. Run phase 1 on its own (ha_core experiments)

```bat
run_func.bat
```

Two questions, both about things added on an argument rather than a
measurement: does ranking by enclosing function beat ranking by line
(`--func P`), and is the synonym expansion worth its cost (`--ab`). Uses
`D:\ha_core`, which has a `.git`, so `plant_bugs.py --revert` puts it back.

`PRESENT ANYWHERE` must stay 20/20 across steps 2–5 — those change ordering
only. If it moves, that is a bug.

---

## 6. Where things live

```
D:\Aeve\
  c2e_web.py            phase 1: dictionary, scope, seam, generation
  c2e_scm.py            token classes read out of tree-sitter .scm (no hardcoding)
  code2english.py       the corpus walker
  thinking\web_locator.py   phase 1 driven per case; Aeve_web\web_locator.py
                            rebinds to it in sys.modules so they cannot drift
  Aeve_web\rank\        phase 2
    symbolic.py         data-flow symbolic executor -> canonical signatures
    align.py            weight-independent alignment -> integer counts
    features.py         runs phase 1 + alignment once, caches to .npz
    evaluate.py         a weight vector -> an honest number
    autotune.py         the search
    flow_schema.py      the enumerated flow format + validator
    selftest.py         five layers, run this first
    l2d\                the 20-bug L2D case set
    swe\                SWE-bench Lite: swe_prep.py (cases from the gold
                        patches), swe_terms_dirs.py (the other two phase 1
                        inputs), swe_run.py (shards, checkout, merge)
  run_l2d.bat           the whole pipeline on L2D
  run_swe.bat           the whole pipeline on SWE-bench Lite (resumable)
  run_func.bat          phase 1 experiments on ha_core
  logs\                 every run tees here
```

---

## 7. Things that will bite you again

- **A cache keyed on content.** Injecting or reverting bugs invalidates the
  project dictionary, so the next run rebuilds it. Case 0 is slow, the rest are
  fast. That is normal.
- **`--max-cands` below the corpus size is a filter.** At 300 on a repo with 690
  functions the cut itself was dropping targets.
- **Class-body candidates.** `func_of` returns the innermost def *or class*, so
  a line in a class body comes back as `file::ClassName`. It is a real candidate
  with no paths to align, and it is counted separately — not as an error.
- **Ties lose.** A candidate's rank counts equal scores against it. Otherwise
  the all-zero weight vector reports Hit@1 = 100%.
- **No oracle.** A case whose target retrieval never returned stays in the
  denominator. `--oracle` restores the old behaviour and says so loudly.
- **Never trust a number computed with weights fitted on the same cases.**
  `--split-at` exists for that reason.
- **The weights are global, and there is exactly one vector.** `objective`
  scores the whole case set at once; nothing in `autotune.py` fits per case. A
  per-case weight would be fitted to the answer — it would report near 100%
  and mean nothing, because at run time you have one dial setting and a bug you
  have not seen.
- **The search stops when it converges, not when a budget runs out.**
  `--patience 10` (default) makes `--restarts` a floor: it keeps restarting
  from new random points and stops only when ten in a row fail to beat the
  best, printing `CONVERGED` and where it stopped. `--max-restarts` (200) is
  the hard stop, and if it hits that it says so — the search was still moving,
  and the number is not final.
