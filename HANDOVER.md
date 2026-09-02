# Aeve — handover to a fresh session

You are picking up a bug-localisation system mid-investigation. Read this whole
file before touching anything. The previous session ran out of context; nothing
is broken, but several things are patched-and-inert and you must not undo them
by accident.

---

## 1. What the system is

Two phases.

**Phase 1 — PRESENCE.** Given a bug report, return a pool of candidate
functions. Measured: **19–20 of 20** on the L2D corpus, pools of ~57–693 out of
782 functions. *Retrieval is not the problem. Do not "improve" it by adding
filters — see §5.*

The chain, all inside `thinking/web_locator.py::candidate_functions`:

1. **project dictionary** — `c2e_web.Web().build()` over every file: vocab,
   whole/part identifiers, postings, `swapctx`, `contains`/`container`. Cached
   on the corpus content signature.
2. **english split** — `english_words(symptom)`, a plain split. Nothing clever,
   deliberately: anything cleverer decides what reaches the dictionary before
   the dictionary gets a say.
3. **scope** — the `dirs` gate from the fast model. An EMPTY list means "search
   the whole repo", and that is a real answer, not a failure.
4. **the swap (the seam)** — `web.land_english()`: English → WordNet and
   morphology → kept only if THIS repo speaks it → the identifiers the repo
   builds from those words. Produces `landed`: {token: weight}, where the
   weight is 1.0 rule-one, 0.9 the repo speaks it, 0.7×sim through WordNet,
   0.5 by containment, 0.055 keyword floor.
5. **generation** — `web.compose(landed, ...)`. Finds the real lines carrying
   the most and rarest of what landed. Nothing is invented; every candidate is
   a line that exists.
6. **collapse** — lines → their enclosing functions, in `_collapse`.

**Phase 2 — RANK.** Order the pool. `rank/features.py` builds a cache,
`rank/align.py` + `rank/symbolic.py` do structural comparison, `rank/autotune.py`
fits weights. Best measured: top-10 13–14/20, top-20 15–17/20.

---

## 2. Standing rules — violating these wastes days

* **Phase 1 = presence, phase 2 = rank.** If the target is not in the pool, no
  weight recovers it. Always report presence separately.
* **A GATE IS FATAL, A BONUS IS NOT.** Anything that REMOVES candidates can
  lose a case with no recovery. Measured: one wrong `dirs` entry lost case 12
  outright. Every filter tried in `compose` cost cases and was demoted to a
  multiplier or disabled. Default to multiplying, never removing.
* **Ties lose** (pessimistic rank) and **a miss stays in the denominator**.
  There is no oracle.
* **Do not hardcode language-specific tables.** Everything must derive from
  `.scm`, the AST, or the corpus. Two hardcoded tables were deleted for this
  reason; do not reintroduce them.
* **Never read where the bug is.** `cases.json` is the answer sheet — use it to
  SCORE, never as an input. Anything you generate (terms, dirs) may read file
  and folder NAMES only.
* **`D:\ansible-devel` has no `.git`** — never mutate it. `D:\L2D` is a test
  corpus and is safe to mutate.
* **Measure inside the pool phase 1 returns**, not over the whole corpus.
  Ranking 1-of-782 is a different, non-existent task. A whole session was
  wasted on this.
* **Do not hand-pick weights.** Every hand-tuned blend lost to a plain
  baseline. Weights belong in `autotune`.

---

## 3. State you are inheriting

**Patched but INERT — do not "clean up" by reverting:**

| file | what | default |
|---|---|---|
| `c2e_web.py` (repo root, NOT `Aeve_web/`) | `LINK_W`, `COHERENCE_W`, `link_relevance()`, `coherence()`, `Web.use_vocab_linkers()` | both weights **0.0**, so behaviour is unchanged |

`c2e_web.py.bak` is the exact pre-patch file. `aeve/web_locator.py.bak` may not
exist — check before trusting it. The patched file behaves exactly like the
backup unless a flag is set.

**HISTORY NOTE.** An earlier revision of this handover described this patch and
`vocab.py` as already on disk when they were not — they lived only in a scratch
container and were never written to `D:\Aeve`. They are on disk now, rebased
onto the current `c2e_web.py` (the one with `polyglot_func_map`), and the
patched file compiles. If a future session finds a mismatch again, trust the
repo, not this document.

**New, standalone, safe to read:**

`vocab.py` (repo root, beside `c2e_web.py` — earlier drafts of this document
said `rank/vocab.py`, which was wrong) — a component's real VOCABULARY (not binding-level
containment). Excludes parameter-only bindings, so `self` went from 344
components to 0. Attributes `self.foo` to the enclosing class. Takes `hops=` for
sublinkers (the vocabulary of what a component calls).

`rank/universal.py`, `rank/linkage_graph.py`, `rank/equation.py`,
`rank/formula.py`, `rank/sense*.py`, `rank/live.py`, `rank/negative_probe.py`
— experiments. Most were negative results; read their docstrings, which record
what was measured rather than what was hoped.

---

## 4. THE THREE THINGS TO DO, shortest first

### (a) `func_p=0.5` — one argument, biggest known defect

**Do NOT pass `func_p` to `compose`.** That was the instruction in the first
revision of this document and it is wrong: `compose` uses `func_p` only to
REORDER `best`, and `web_locator` calls it with `n=10**7`, so every line
survives and `_collapse` then sums the scores order-free. Passing it changes
nothing.

The normalisation has to be applied AFTER `_collapse`, on the collapsed
function score:

    score /= len(lines) ** p          # p = 0.5

That is where the 0.881 correlation below actually lives.

**Measured: `corr(function score, number of qualifying lines) = 0.881.`** A
function's score is 88% a count of its own lines. `ludo/main.py::run` tops the
list with 198 lines because it is the longest function, not because it matches.

`func_p=0.5` measured top-10 6 → 8. `func_p=1.0` is worse (full averaging lets a
one-line function with one lucky token win) — the code comment says so and the
measurement agrees.

### (b) `LINK_W=2.0` with `vocab.py`'s vocabulary — largest measured gain

Admission is `t in landed` — the token alone. So `__init__` is landed for any
query touching a constructor and every `__init__` in the project is admitted
identically. `link_relevance()` asks instead: of the components containing this
token, how much of THEIR vocabulary did the query reach? `Board.__init__` sits
among board/pieces/players; `Tokenizer.__init__` among tokens/pos/source.

Requires swapping `vocab.build()`'s output into `web.contains` / `web.container`
— the binding-level version works but measures weaker. This is now wired as an
opt-in method, so no external plumbing is needed:

    import c2e_web
    c2e_web.LINK_W = 2.0
    web.use_vocab_linkers(PROJECT_ROOT, hops=0)

`use_vocab_linkers` imports `vocab` from beside `c2e_web.py` and replaces both
dicts. Nothing calls it; the web is untouched until you do.

**These numbers were measured in a scratch container and the patch was never
saved, so they are NOT reproduced on this disk.** Re-measure before building on
them.

    config                        presence  median  top1  top5  top10
    today                           18/20       14     0     4      6
    linkers 2.0, hops 0             18/20        8     4     7     11
    linkers 2.0, hops 1             18/20       14     5     8      9

Hops 0 wins top-10 and median; hops 1 wins top-1 and top-5, and saturates (hops
2 is identical). Neither dominates — this should be a FITTED WEIGHT (a decayed
second hop), not a switch.

### (c) Coherence filtering on `landed` — untested, addresses the root cause

**The root cause of junk generation:** `land_english` maps each report word to
identifiers INDEPENDENTLY and never reassembles them. "The streak counter never
resets" produces the union of everything reachable from `streak` (which lands on
`uvicorn`, `host`, `sandbox` — the streaking-as-running sense), from `counter`,
and from `reset`. Nothing checks whether those belong together. So `compose` is
matching the union of everything any single word could have meant, which
describes nothing, so the lines matching it are about nothing.

Measured: **61% of landed tokens arrive at or below the keyword floor (≤0.2)**,
and `min_hit=1` admits a line on any single one.

Raising thresholds does not fix this — two junk tokens are barely harder to hit
than one. `min_hit=2` cut 68% of lines and top-10 stayed at 6.

**The fix is standard IR** (query-expansion coherence filtering): keep an
expanded term only if it co-occurs with another high-weight query term in the
corpus. Drop the rest. Applied to `landed` BEFORE `compose` runs — about ten
lines. Inputs already exist: co-occurrence in `rank/sense_vec.py`, component
vocabulary in `vocab.py`.

**EXACTLY WHERE AND EXACTLY WHAT.** Do not reinterpret this — build this.

Insertion point: `thinking/web_locator.py`, immediately after line ~374

    landed = web.land_english(words, only=only or None, hop=hop)
    landed = _cohere(web, landed, words, ...)          # <-- HERE
    ...
    hits = web.compose(landed, ...)                    # unchanged

The rule, precisely:

    ANCHORS   = tokens in `landed` with weight >= 0.9
                (rule-one 1.0 and repo-speaks-it 0.9 -- these are the terms the
                 query is CERTAIN about)

    KEEP a token t if ANY of:
      1. landed[t] >= 0.9                    an anchor is never dropped
      2. t shares a COMPONENT with an anchor
         i.e. vocab.container[t] & vocab.container[anchor] != {}
      3. t CO-OCCURS with an anchor in the corpus
         i.e. they appear on the same line somewhere:
         sense_vec.cooccurrence, or cheaply
         web.lindex[t] & web.lindex[anchor] != {}

    DROP everything else.

Worked example, and the case this exists for. Report: "the streak counter never
resets after a penalty". `land_english` returns tokens reached from `streak`
(uvicorn, host, sandbox -- the streaking-as-running sense), from `counter`, and
from `reset`. Anchors are whatever came in at >=0.9. `uvicorn` shares no
component and no line with any anchor, so it goes. `consecutive_sixes` shares
both, so it stays.

Guardrails, in this order:

  * IF `landed` HAS NO ANCHORS (>=0.9), DO NOTHING. Return it untouched. Some
    reports are pure symptom -- "it just hangs forever" -- and have no certain
    terms. Filtering against nothing would empty the query.
  * MEASURE PRESENCE FIRST, before any ranking number. This is the only
    REMOVAL in the pipeline and removals are fatal. If presence drops below
    19/20 on `dirs_blind.json`, stop.
  * If presence drops at all, demote it: instead of dropping a token, MULTIPLY
    its landed weight by ~0.3. Same signal, no fatality. Try this second even
    if the filter looks fine -- it may score better anyway.

Report `len(landed)` before and after. Today's baseline: 61% of landed tokens
arrive at or below the 0.055 keyword floor, so a large cut is expected and is
not by itself evidence of a problem.

---

## 5. Traps that already cost a session

* **Git LFS**: `.gitattributes` had `*.json filter=lfs`. Every JSON input became
  a 129-byte pointer. If a JSON file is ~129 bytes, run `git lfs pull`.
* **Module shadowing**: a stale `c2e_scm.py` and a stale `web_locator.py` two
  directories up were shadowing the real ones — construct axes were silently
  off and `dirs` was silently unsupported. Check `module.__file__` before
  believing a failure.
* **`dirs.json` is `{id: {"dirs": [...], "prefer": [...]}}`**, not
  `{id: [...]}`. Passing the dict makes `list()` return its KEYS and the gate
  matches nothing. This faked a retrieval failure of 12/20 when the truth was
  20/20.
* **Scoring a miss as `len(pool)+1`** breaks when the pool has been emptied —
  misses then count as excellent ranks. A miss must never count toward top-k.
* **`autotune --cut` was ignored** (hardcoded to Hit@10). Fixed, but check any
  older result that claimed to use it.

---

## 6. How to verify you have not broken anything

    cd D:\Aeve
    python Aeve_web\rank\sense_phase2.py --root D:\L2D ^
      --cases Aeve_web\rank\l2d\cases.json ^
      --symptoms Aeve_web\rank\l2d\symptoms.json ^
      --terms Aeve_web\rank\l2d\terms.json ^
      --dirs Aeve_web\rank\l2d\dirs_blind.json ^
      --intents Aeve_web\rank\l2d\intents.json

Expect **presence 19/20** with `dirs_blind.json` (20/20 with the older
`dirs.json`, whose provenance is unverified). If presence drops, you broke
phase 1 — stop and find out why before looking at any ranking number.

Absolute numbers from different harnesses are NOT comparable — some gate
directories themselves instead of going through `candidate_functions`. Trust
deltas within one harness.

---

## 7. Open questions worth your judgement

* Everything was measured on 20 cases. One case is 5 points. The 240-case
  SWE-bench set (`Aeve_web/rank/swe/`) is where any of this gets decided.
* `dirs.json`'s provenance is unverified — it may have been written with
  knowledge of the answers. `dirs_blind.json` was generated from names only and
  costs one case of presence (19/20 vs 20/20). Prefer the blind one.
* Phase 2's ceiling is set by the fast model's guessed flow. When the guess was
  good, equation matching put the target at rank 2 with no vocabulary at all;
  when it was bad, nothing recovered. That dependency is worth a deliberate
  decision.
