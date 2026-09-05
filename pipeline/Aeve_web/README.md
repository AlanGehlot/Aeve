# Aeve_web — how a bug report becomes a ranked list of functions

A user writes a sentence. Somewhere in a repository of ten thousand files there
is a function that has to change. This is what happens in between.

It is two phases and they fail in completely different ways, so the first thing
to internalise is where the boundary is:

> **Phase 1 decides PRESENCE. Phase 2 decides RANK.**
> If the answer is not in the pool phase 1 hands over, no weight in phase 2 can
> recover it. When a number is bad, look at presence first — always.

---

## The whole thing on one screen

```
   "crashes with an index error on basically any input file"
                 |
                 |  three things from a fast model:
                 |    the guessed data FLOW + possible names   (--intents)
                 |    the query EXPANSION                      (--terms)
                 |    the DIRECTORY pick                       (--dirs-file)
                 v
 ========================== PHASE 1 — generation =========================
   c2e_web.py, thinking/web_locator.py
     1  PROJECT DICTIONARY    every token, identifier, posting, swap context
     2  ENGLISH SPLIT         the sentence -> plain words
     3  SCOPE                 the model's directories gate the search
     4  THE SEAM (the swap)   english -> WordNet/morphology -> kept only if
                              THIS repo speaks it -> the identifiers the repo
                              actually builds from those words
     5  GENERATION            the real lines carrying the most of them
     6  COLLAPSE              lines -> their enclosing functions
                 |
                 v      ~100-900 candidate functions ("the pool")
 ========================== PHASE 2 — ranking ============================
   Aeve_web/rank/
     symbolic.py   each candidate -> canonical data-flow paths
     align.py      guess path vs candidate path -> 135 integer counts
     evaluate.py   counts . weights -> one score per candidate
     autotune.py   search the weights on TRAIN, report on TEST
                 |
                 v
           a ranked list of functions
```

---

# PHASE 1 — generation

Owned by `c2e_web.py` (the engine) and `thinking/web_locator.py` (the per-case
driver; `Aeve_web/web_locator.py` rebinds itself to that module in `sys.modules`
so the two import paths cannot drift).

## 1. The project dictionary

`Web().build(files)` walks every Python file and builds the tables everything
else is keyed on:

| table | what it holds |
|---|---|
| `vocab` | every token and how often it occurs |
| `whole` | whole identifiers, counted once per (file, token) |
| `part` | the pieces identifiers split into |
| `lines` | `(file, line, token sequence)` for every line |
| `post` | token -> the lines carrying it (capped at 40,000: a cap, not a filter) |
| `df` | how many FILES a token appears in — the idf source |
| `contains` / `container` | `declared_in`: the methods a class defines, its class attributes, every `self.x` assigned anywhere inside it, every parameter a function takes |
| `swapctx` | for each swappable position, what the corpus normally puts between those neighbours |
| `pscope` | path word -> files, minus any word owning >20% of the corpus |

That last exclusion is not cosmetic: the checkout directory prefixes every
path, so without it "restrict to the named scope" silently became a no-op.

The build is the expensive stage — 198s for ha_core's 10,079 files — and it is
cached to disk **keyed on the content signature of the corpus**, not on mtimes.
So planting or reverting bugs invalidates it and the next run rebuilds. That is
why the first case of a run is slow and the rest are fast, and why the SWE-bench
run is one build per commit.

## 2. English split

`english_words(symptom)` — a plain split, deliberately. Anything cleverer
decides what reaches the dictionary before the dictionary gets a say.

## 3. Scope — the gate

The single most destructive stage when it is wrong, because a file outside the
gate is never searched and no ranking recovers it.

**The model's directory pick is the gate.** It is shown the repository's
directory names and the report, nothing else, and names the directories that
could hold the bug. `scope_of` — which takes the first word of the complaint
that matches a path — is only the fallback when no pick was supplied.

Two rules learned the hard way, both measured:

* **The chooser outranks `scope_of` even when they merely disagree in degree.**
  Intersecting them cost two cases on L2D: `scope_of` picked `keyword` →
  `codegen/keyword_manager.py`, one file, legally inside the gate, and the
  intersection dropped `parser/` where the bug was.
* **An empty answer from the chooser means the WHOLE REPO, not `scope_of`.**
  An empty `dirs` list used to leave `scope_of` in charge, which reinstated
  exactly the guess the channel exists to replace. flask-4045 — *"Raise error
  when blueprint name contains a dot"* — names no path and no module, the
  chooser returned `[]`, `scope_of` latched onto something else, and `compose`
  returned zero lines from the target file.

The gate also admits the directory of any file whose **name** carries one of the
query terms (6+ characters, tests excluded). Same evidence the chooser had,
applied mechanically, so it cannot miss what it is looking straight at.

## 4. The seam — english in, project tokens out

`land_english(words, only, hop)`. This is the piece the whole architecture rests
on, and it is where "the user's English" becomes "identifiers this repo uses".

For each word:

* **Rule one, scoped.** If the word is already an identifier *here* — inside the
  named component, or genuinely rare corpus-wide — keep it at **1.0** and do not
  expand. Unscoped, this short-circuited everything: at eighteen thousand files
  every ordinary English word is an identifier somewhere, so `empty`, `time`,
  `connected` never reached WordNet at all.
* Otherwise, if the repo speaks it, keep it at **0.9** *and* bridge as well.
* **Rule two, also scoped.** `bridge(w)` — WordNet plus the project's own
  morphemes — proposes related words, kept at **0.7 × similarity** only if THIS
  component speaks them. `set` bridges to `circle` and `band`, and those mean
  nothing unless the component uses them.
* **The floor.** Every language keyword and operator lands at **0.1**, so a line
  like `return false` is reachable at all.
* **The backoff.** If almost nothing landed, `scope_vocab` adds sixty
  mid-frequency identifiers of the component at **0.3** — chosen without reading
  the report.

Those numbers matter when you read a diagnostic: **anything at or below 0.3 is
the floor, not evidence.** A function always overlaps `landed` on `return` and
`=`. A real bridge scores 0.7 or above.

## 5. Generation — real lines, nothing invented

`compose(landed, only, run=8, min_hit=1)` walks the stored lines of the scoped
files. There is no code template and that removal is the point: the previous
version carried a hand-written table of shapes and could only ever find what it
was written to find.

* imports and bare `class` lines are skipped — a bug is never there, and the
  import block is the densest place for rare names in any component
* a line is admitted on `min_hit` landed tokens
* score is `sum(landed[t] × min(idf(t), 6) × tok_weight(t))` normalised by line
  length, so three rare names on a long line cannot beat one on the line that
  matters
* plus `3.0 × oddity` — how far the line disagrees with its own codebase
* optionally `× prefer_w` for files the model named as worth reading first

## 6. Collapse

Lines become their enclosing function via `func_of`, scores are summed per
function, and the result is capped (`--max-funcs`, then `--max-cands` when the
feature cache is built).

Module-level lines are dropped — they have no enclosing function and nothing to
build a fix prompt around. That is a real hole, roughly 20% of the pool, and it
is stated rather than hidden.

**Two caps to keep in mind.** On a 37,000-function repository a 900-function cap
is 2.4% of the corpus, and a hundred query terms will fill it with near-ties
before the target arrives. Measured on SWE-bench Lite, the caps alone cost 44
targets retrieval had already found.

---

# PHASE 2 — ranking

Owned by `Aeve_web/rank/`. Input is the pool; output is an order.

## The idea

The fast model cannot know what the buggy function is *called* — that is the
whole reason L2D exists as a test, since on Home Assistant the tuner just
learned to guess `async_setup_entry`. But it can guess the **shape of the data
flow**: a call, a comparison, a branch, a return. So rank candidates by how well
their real control and data flow matches the guessed one, with the name as a
secondary signal.

## symbolic.py — a function becomes canonical paths

An AST walk with substitution. Assignments substitute, so every operand carries
its own derivation:

```python
n = len(items)
if n >= limit:            ->   COMPARE(GtE, CALL(f0, v0), C<int>)
    return False
```

Then `canonicalise()` renames by first appearance — an order-preserving
bijection — and emits four signatures per operation:

| level | what it keeps | catches |
|---|---|---|
| `strict` | the exact substituted signature | the same code |
| `iso` | canonically renamed | the same shape, different names |
| `shape` | the head plus the operator | `>=` vs `>` — the off-by-one signal |
| `kind` | just the operation kind | a call is a call |

Bounds: `MAX_PATHS 64` branches, `MAX_DEPTH 6` substitutions, `MAX_SIG 400`
characters. About 1.5 ms per real function.

`MATCH_SHAPE` exists because a model writes flat `COMPARE(GtE, v1, v2)` and real
code is `COMPARE(GtE, CALL(f0, ATTR(v0, a0)), ATTR(v0, a1))`. Those can never
iso-match, so without the shape level the operator identity — the actual bug
signal — collapsed into "both are comparisons".

## align.py — comparison without weights

`SequenceMatcher` over the two operation streams, and every operation lands in
exactly one of six outcomes:

```
MATCH_STRICT  MATCH_ISO  MATCH_SHAPE  MATCH_KIND  INSERT  DELETE
```

crossed with 22 operation kinds (`ASSIGN`, `CALL`, `BRANCH_TRUE`, `TRY`,
`EXCEPT`, `LOOP_BODY`, …) = **132 structural features**, plus 3 scalars
(`lexical`, `name_sim`, `n_paths_ratio`) = **135**.

The point: **alignment does not depend on the weights.** So it is computed once,
cached as integers, and tuning becomes a matrix multiply. `features.py` builds
that cache; identical count vectors are deduplicated into a table and each pair
becomes an index into it. The old format was 1.3 GB for 345 cases.

## evaluate.py — counts to a score

```
score(candidate) = Σ_paths max over (guess path, candidate path) of  counts · w
                 + lexical · w_lex + name_sim · w_name + …
```

Per candidate, each of its paths is matched against its best guess path, those
maxima are summed, and the scalars are added. All of it is `reduceat` and
`bincount`, because the tuner calls it thousands of times.

Two rules that decide the headline:

* **Ties lose.** Rank is `1 + (scoring higher) + (scoring equal)`. Optimistic
  ties would report Hit@1 = 100% for the all-zero weight vector, and a tuner
  maximising Hit@1 finds that immediately and calls it a discovery.
* **A miss is a miss.** A case whose target retrieval never returned scores rank
  infinity and stays in the denominator. `--oracle` restores the old behaviour
  and says so loudly, because it makes every Hit@k mean "given the answer was
  already in the pool".

The **confidence gate** is a MODE, not a weight: `conf · name + (1−conf) ·
structure`. A tunable blend would be bilinear in the weights and destroy the
linear scoring path, so it is chosen by cross-validation rather than tuned.

## autotune.py — finding the weights

* **One weight vector for ALL cases.** `objective` scores the whole case set at
  once. A per-case weight would be fitted to the answer.
* **Lexicographic objective:** `(Hit@10, Hit@5, Hit@1, MRR)`, compared as a
  tuple. A blended objective trades a first place for two tenth places.
* **Three bases**, because 135 parameters on 300 cases is a lot of freedom:
  `coarse` (9 — one per outcome plus the scalars), `mid` (27), `full` (135).
  Chosen by k-fold CV inside TRAIN, as is the gate. TEST is never touched.
* **Search:** coordinate descent → compass → perturbation, restarted from random
  points until `--patience` restarts in a row fail to improve. It stops because
  it converged, not because a budget ran out.

Before any of that it prints the **CEILING** — the fraction of cases whose
target is in the pool at all. That is the maximum any weight vector can reach,
and everything above that line is a phase 1 problem.

---

## When the number is bad, in order

1. **`flow_audit.txt`** — is the flow file real, or generator filler? Names like
   `f0/f1/f2` and notes like `path 1` mean the structural layer is being fed a
   constant.
2. **`PRESENT (capped)`** — the ceiling. Below it, nothing else matters.
3. **`swe_ceiling.py`** — splits the misses into gate / full pool / seam, which
   need completely different fixes.
4. **`swe_seam.py`** — for the seam ones, what landed, what the function is
   actually made of, and which of the four failures it is.
5. **PARETO** — of the cases retrieval found, how many are beaten on structure
   AND lexical AND name simultaneously. Those cannot be fixed by moving dials.
6. **Hit@k**, last, on TEST only.

## The files

```
Aeve_web/
  web_locator.py        shim -> thinking/web_locator.py (same module object)
  rank/
    symbolic.py         AST -> canonical data-flow paths
    align.py            two paths -> 135 integer counts
    features.py         runs phase 1 + alignment once, caches to .npz
    evaluate.py         weights -> scores -> honest ranks
    tune.py             the parameter bases
    autotune.py         the search, the ceiling, the Pareto diagnostic
    flow_schema.py      the enumerated flow format the model must produce
    regen_intents.py    ask the model again, with the validator's complaints
    errors.py           fail loud: DataError, FlowError, Tally
    selftest.py         five layers — run this first, always
    l2d/                the 20 injected bugs in a private repo
    swe/                SWE-bench Lite: prep, inputs, runner, diagnostics
```

`selftest.py` proves isomorphism holds and discriminates, that `try/except` is
visible, that the bounds bind, that the vectorised scorer equals the naive one,
that the all-zero vector scores Hit@1 = 0, and that malformed input raises
instead of quietly scoring zero.
