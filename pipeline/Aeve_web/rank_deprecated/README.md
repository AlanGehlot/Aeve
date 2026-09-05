# `rank/` — the filtering and ranking stack, rebuilt

Retrieval already owns *presence*: `web_locator` derives the candidate lines
from the symptom and collapses them onto enclosing functions. Everything in
this directory is what happens **after** that — cutting the pool down and
putting the right function at the top.

This replaces `advanced_symbolic_scorer.py`, `pipeline_*.py` and `tune_*.py`.
Those are left in place; nothing here imports them.

---

## Run order

```
python selftest.py                              # always, before trusting a number
python regen_intents.py --cases ... --out intents.json
python features.py --cases ... --intents intents.json --out f.npz
python autotune.py f.npz --group auto --report gap.json
```

`tune.py` is the simpler single-basis version; `autotune.py` is the one to run
on the 350-bug set.

`selftest.py` checks every layer as a property (not a golden output) and
finishes by proving the vectorised scorer agrees with a naive reference
implementation to 1e-3. If it fails, no number below it means anything.

---

## The layers

### `symbolic.py` — data-flow isomorphism

Assignments **substitute**, so by the time control reaches `return total` the
operand carries its whole derivation: `ARITH(Add, CALL(f0, v0), CONST(int))`.
Two functions with entirely different identifiers unify when the algebra
agrees; a `>=` changed to `>` does not.

Each path is canonicalised **once**, producing three signatures per operation:

| | |
|---|---|
| `strict` | names kept — `CALL(connect, client)` |
| `iso` | names abstracted by first-appearance order — `CALL(f0, v0)` |
| `shape` | outermost form only — `COMPARE:GtE` |

First-appearance renaming is an order-preserving bijection, so `iso` equality
is consistency-checked across the whole path by construction.

**Fixed from the old scorer:**

- **`try` / `except` / `finally` / `with` / `match` were invisible.** The old
  `execute_stmts` handled seven statement types and fell through on the rest —
  so an `ast.Try` contributed no operation *and its body was never walked*. The
  module's own README used a try/except flow as its motivating example.
- **Unification was per-operation.** Two regex passes recomputed the renaming
  inside every comparison, so `f(a, b)` and `g(x, x)` could unify at one
  operation and contradict themselves at the next. That is not isomorphism.
- **The path cap was dead code.** `self.paths` never exceeded one element and
  `execute_stmts` never touched it; the only real limit was an undocumented
  `current_states[:50]`. Bounds are now named constants with stated costs
  (`MAX_PATHS`, `MAX_DEPTH`, `MAX_SIG`) and the selftest checks each one binds.

Measured: ~1.5 ms per real function (2,450 stdlib functions in 3.8 s).

### `align.py` — alignment without weights

The alignment does not depend on the weights. `SequenceMatcher` matches
operation kinds; whether two operands unify is a property of two strings. Only
the multiplication at the end changes.

`align()` runs once and returns integer counts. `score = features @ weights`.

Per operation kind, six mutually exclusive outcomes — `MATCH_STRICT`,
`MATCH_ISO`, `MATCH_SHAPE`, `MATCH_KIND`, `INSERT`, `DELETE` — so a weight
vector can say
"reward an isomorphic return, ignore an isomorphic assignment, punish an
unpredicted branch", which one `base_pts` per kind could not.

This is why `tune_all_weights.py` took hours: it re-ran `SequenceMatcher` and
two `re.sub` passes per matched operation, for every candidate, for each of
~390 weight vectors.

### `features.py` — build the cache once

Writes a compact `.npz` instead of a 1.3 GB JSON. Three things made that file
that size, none of them the data: `llm_paths` was stored **once per candidate**
(identical for every candidate in a case), paths were stored as objects and
re-aligned on every evaluation, and unbounded substitution made operands
enormous. Here the alignment counts are deduplicated into a row table and the
pairs become indices into it.

**Two riggings removed:**

- **No oracle injection.** `pipeline_massive.py` inserted the target with
  `score 0.0` whenever retrieval missed it, making presence 100% by
  construction. A case whose target was never retrieved is now kept with
  `has_target = False` and counts as a miss. `--oracle` restores the old
  behaviour explicitly, and every report says so in capitals when it is on.
- **No denominator shrinking.** A case with an empty pool used to vanish during
  serialisation while the tuner divided by what survived. Every case now
  appears in the `case_*` arrays whatever happened to it.

The top-N cut is reported as what it is: `present_raw` vs `present_capped`. If
they differ, the cap is costing answers.

### `evaluate.py` — the metric

- **Ties lose.** Rank is `1 + (higher) + (equal)`. Optimistic ties would report
  Hit@1 = 100 % for the all-zero weight vector, and a tuner would find that
  immediately and call it a discovery. The selftest checks this.
- **A miss is a miss.** Unretrieved targets rank at infinity and stay in the
  denominator.
- **Function level is the headline.** Every old tuner but one ranked *files*
  (`max` over the file's functions) — a much easier target, and not what the
  shortlist stage consumes. Both are printed; function level is the answer.

### `tune.py` — an autotuner that actually tunes

`tune_massive.py` printed `=== OPTIMAL UNIVERSAL POINTS FOUND (TRAIN SET) ===`
above a hardcoded literal: `best_op` was fixed, `op_w` was assigned and never
read, and there was no search in the file — so its train/test split was
comparing identical weights on both halves. The tuners that *did* search
(`tune_weights_6d`, 4,096 grid points; `tune_all_weights`, ~390 steps) had no
holdout at all and reported their own training maximum.

Here the search runs, sees **TRAIN only**, and TEST is scored once at the end.

Overfitting is fought with parameter count. The full vocabulary is 135 weights;
the search runs over a tied parameterisation `w = M · θ`:

| `--group` | parameters | |
|---|---|---|
| `coarse` | 9 | one weight per outcome + three scalars (default) |
| `mid` | 27 | outcome × {control, data, exit, other} |
| `full` | 135 | every outcome-kind pair — for comparison |

Run `coarse` against `full`: if `full` wins on train and loses on test, that is
overfitting made visible instead of argued about. A `GENERALISATION GAP` line is
printed either way.

The objective is **MRR**, not Hit@10 — Hit@k is a step function, so most weight
changes leave it exactly flat and coordinate descent has nothing to descend.
Two baselines (lexical only; lexical + name similarity) are scored first, so a
tuned number has something it must beat.

### `autotune.py` — chase 100% Hit@10, and say what is stopping it

**Weights cannot reach 100% on their own, and the run says so up front.** A
case whose target retrieval never returned is not in the pool, so no weight
vector ranks it anywhere. The reachable maximum is printed first:

```
CEILING = (cases whose target survived retrieval) / (all cases)
```

If the ceiling is 92 %, then 92 % *is* 100 % for a tuner and the other 8 % is a
retrieval problem — wider scope, higher `--max-cands`, better expansion — not a
weights problem. Chasing it here would only overfit the cases already
reachable. Every remaining miss is labelled **unreachable (retrieval)** or
**ranked too low (tunable)**, with the case listed, so the two never get
confused.

The objective is the tuple `(Hit@10, Hit@5, Hit@1, MRR)` compared
lexicographically — Hit@10 is never traded away for a better MRR, which a
blended objective would happily do, and MRR is last purely to break the ties
that step metrics leave everywhere.

Three stages per restart, affordable because scoring is a matmul (a full
evaluation over 350 cases is ~0.05 ms): coordinate descent on a grid → compass
search with a shrinking continuous step → random perturbation accepting only
improvements, which shakes the search off the plateaus the first two stall on.

`--group auto` picks the parameterisation by **k-fold CV inside TRAIN** (9 /
27 / 135 parameters) and refits before touching TEST once. Ties go to the
fewest parameters. Running all
three against TEST and keeping the winner would be fitting to TEST with extra
steps.

### `flow_schema.py` + `regen_intents.py` — the guess, constrained and checked

**What this fixes, measured.** All 345 entries of `dataset_all_intents.json`
held the same stub, `def process(x): return x`:

```
distinct flow_pseudo_code values : 1
distinct possible_names lists    : 342     ← real
name_confidence                  : 0.3–0.9 ← real
```

So the structural half of the pipeline was fed a **constant** for the entire
345-case run. Nothing raised. The README's 11.6/37.2/58.0 and 5.8/30.8/53.8 are
lexical + name similarity with noise on top — and because the dynamic formula is
`conf·name + (1−conf)·structural`, the *blind* low-confidence cases were
weighted hardest toward that noise, which is exactly where results looked worst.
The Path Tracer has never been tested at scale. (`subagent_l2d_hard.json` has 20
entries with 20 distinct branchy flows, so the 20-case runs did exercise it.)

**The model now emits operations, not pseudo-code.** The old path was: ask for
Python → `%wild%` regex → a `'): '` layout guess → `ast.parse` → symbolic
execution. Four transformations between intent and comparison, each able to
change the answer, none able to report that it had. Now `submit_flow` takes the
operation list directly — `kind` is an enum the *provider* enforces, so "flow
silently became one RETURN" is not expressible.

**Paths are enumerated, not derived.** The scorer consumes paths; deriving them
from one blob is where 345 guesses collapsed to a single straight line. The
model lists them: guard-fails is one path, guard-passes is another.

**Names are optional and both kinds pay.** A slot (`v0`, `f1`) when the model
has no idea; a real guess (`connect`) when the report suggests one. Both go
through the same canonicaliser, so admitting ignorance costs nothing while a
lucky name can still reach `MATCH_STRICT`.

`regen_intents.py` forces the tool call, validates every reply, and **feeds the
validator's complaint back** on retry — "you used a BRANCH but gave only one
path" — rather than re-asking the identical question. A case that never
validates is a hard failure; nothing is written. `--validate-only` runs the
same checks over replies you generated elsewhere (a subagent, a transcript),
which is what `extract_massive_intents.py` should have done.

### `MATCH_SHAPE` — why the operator match was being lost

A model guessing at unseen code writes flat operands, `COMPARE(GtE, v1, v2)`.
Real code, after substitution, carries the derivation,
`COMPARE(GtE, CALL(f0, ATTR(v0, a0)), ATTR(v0, a1))`. Those are never
isomorphic — so **which comparison operator the branch uses**, the exact thing
separating `>=` from `>`, was collapsing into `MATCH_KIND`. A third signature
level between `iso` and `kind` compares outermost forms and lets it count.
Measured on a real guess against the right function vs the same function with
`>` instead of `>=`: **5 shape matches vs 2.**

### `dataset_swe.py` — real bugs

`dataset_builder.py` sampled 345 **intact, working** functions and had a model
invent symptoms. Nothing was mutated, there was no patch, and every "bug" was a
function doing exactly what it was written to do. That is a retrieval benchmark,
not a bug benchmark.

Here a case is a SWE-bench instance: the repository at `base_commit` (bug
present, nobody synthesised it), the issue text a user actually wrote, and the
function the maintainer's gold patch had to change.

Both patch shapes are handled. A modifying patch has `-` lines whose numbers
exist in the pre-image. An **insert-only** patch has none — but the insertion
still lands inside a function, so the added lines are spliced back into the
pre-image and the enclosing function is read off the result. Insertions that
create a *new* top-level function are excluded and counted: asking a ranker to
retrieve a function that does not exist yet is not a fair question.

Patches touching more than one function are excluded too — there is no single
right answer at rank 1, and keeping the first would score the others as
failures.

---

## Also fixed, upstream in `c2e_web.py`

The label fallback in `func_map` matched `try:`, `else:` and `finally:` — they
end in a colon and contain no space — so every line inside a `try` block was
attributed to a function named `try`. Measured on 155 stdlib files: **139 func
maps wrong, 11,231 lines recovered.** In the live pipeline this split a target
function's own body away from it *and* put a phantom `store.py::try` candidate
into the pool competing with it. Now guarded with `.isidentifier()` and
`keyword.iskeyword()`; assembly labels still work.

`get_ts_query` also now follows `; inherits:` via `c2e_scm._read_with_inherits`,
so a language whose `locals.scm` is only an inherits line no longer compiles to
an empty query and silently fall back to the Python indentation walk.

## Also fixed, elsewhere

**`web_locator` is one module again.** `thinking/web_locator.py` holds the
implementation; `Aeve_web/web_locator.py` rebinds `sys.modules[__name__]` to it,
so both import paths return *the same module object*. They cannot drift,
`__file__` tells the truth about what ran, and `_WEB_CACHE` is shared — under
the two copies, a process importing both built the corpus twice (~200 s each on
ha_core). No caller changes: `from web_locator import candidate_functions, _web`
still resolves.

**`get_structural_signature` restored** in `advanced_symbolic_scorer.py`.
`pipeline_signatures.py` imported it, it wasn't there, so that script raised
`ImportError`, `raw_scores_all_features.json` couldn't be regenerated, and
`tune_all_weights.py` — which reads it — had no way to run. It's now implemented
on top of `rank/symbolic.py`, so that file no longer carries a second,
divergent notion of what a function's structure is.

---

## Failure policy: a wrong answer is worse than no answer

`errors.py` splits failures in two, by one test — *could this make a number
wrong without anyone noticing?*

**Contract violations raise, immediately.** A missing intent, a legacy
`flow_pseudo_code` field, a malformed case, fewer symptoms than cases, a
degenerate set of flows, a retrieved target whose source will not parse. There
is no sensible default for any of them: scoring a missing target as a miss
understates the ranker, skipping it shrinks the denominator, and *both have
already happened in this project*.

**Environment noise is counted against a tolerance.** A repository contains
files that do not parse; that is a fact about the repository, not a bug, and
aborting a 350-case run over one is useless. So `Tally` counts them, prints the
count, and raises when the fraction stops looking like noise — 2% of a corpus
failing to parse is normal, 40% means the wrong parser, language or directory,
and that must stop the run rather than quietly halve the corpus.

Everything strict is on by default. `--no-strict`, `--legacy-intents`,
`--allow-missing-intents` and `--min-distinct` exist so that relaxing a check is
a visible decision in the command line rather than a check that was never there.

## What these numbers will and will not say

Ranking the function a correct fix must touch is **localisation, not repair**.
These are not resolve rates and are not comparable to one. Presence remains the
ceiling: nothing here can recover a case retrieval never returned, which is why
that count is printed beside every result.
