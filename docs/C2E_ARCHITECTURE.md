# c2e — the bug localizer, as it actually works

`code2english.py` takes one sentence from a user and returns a ranked list of
functions that might contain the bug they are describing.

```
"my shelly binary sensor is showing some other setting instead of the right one"
        -> homeassistant/components/shelly/binary_sensor.py::RpcBluTrvBinarySensor.__init__
```

Corpus for every number in this document: **ha_core, 15,831 Python files,
~122,000 functions**. Twenty synthetically planted bugs.

---

## 1. The one-paragraph version

The repository is indexed **once**, offline, into three SQLite databases. At
query time nothing is scanned: the symptom is turned into anchor words, two
FTS5 gates narrow ~122,000 functions to ~1,500, those get rendered into English
and scored by three independent rankers, and the ranked lists are fused. Total
6–13 seconds, zero model tokens (the embedder is local).

This is **index-then-look-up**, the opposite of the agentic `rg`-on-demand
approach. The trade is stated honestly in §7.

---

## 2. Data flow

```
  symptom  "my shelly binary sensor is showing some other setting..."
     |
     v
 [1] anchors_from + select_anchors        words -> weighted anchors, by df
     |
     v
 [2] FILE GATE            FTS5 over file text + PATH INDEX
     |                    15,831 -> ~600 files          (--max-files)
     |                    + reservation for rare anchors (--reserve-frac)
     |                    + plan prior admits files      (--plans, pin_files)
     |                    + graph neighbours admitted    (--graph-gate)
     v
 [3] build_index          Python `ast` -> English prose, per function
     |                    ~600 files -> ~14,500 units
     v
 [4] FUNCTION GATE        FTS5 over per-function keywords (Rust-built)
     |                    14,500 -> 1,500                (--func-keep)
     |                    + admit floor: top-N gated files (--admit-top)
     |                    + FORCED: files admitted non-lexically bypass entirely
     v
 [5] THREE RANKERS        over the same 1,500 units
     |   lexical      inverted index, sum of IDF
     |   structural   name / literals / operators / path / shape, weighted
     |   vector       all-MiniLM-L6-v2, sliding windows, max-pooled
     v
 [6] BOOSTS              prior_boost, link_boost, auto_prior,
     |                   graph propagation, git evidence
     v
 [7] FUSION              RRF (k=60), RRF (k=1), CombSUM, min-rank
     v
  ranked functions
```

---

## 3. Stage by stage

### [1] Anchors

`anchors_from` splits the symptom into identifier-shaped tokens; `select_anchors`
keeps the ones whose document frequency makes them discriminating. Words that
appear everywhere are dropped — which is why `helpers` is not an anchor even
when the user types "my helpers", and why that case has **no lexical route at
all**.

Three stoplists filter the query and nothing else: `_STOP` (English),
`_SCAFFOLD` (words the renderer emits for every function — `function`, `call`,
`return`, `value`), and `_JUDGEMENT` (~55 words a reporter uses about a bug —
`wrong`, `broken`, `showing`, `instead`).

The index still holds every token. Only the **query** is filtered, so a
genuinely rare use of `value` still matches.

> Why `_JUDGEMENT` exists: the symptom "it's showing … on my shelly" was read as
> a query for the identifier `is_on`, which exists on every entity in the repo.
> `RpcBinarySensor.is_on` beat the real bug 25.1 to 13.6, and 23.0 of that 25.1
> came from `is`, `on` and `value`.

### [2] File gate — `FileGate.candidates_ranked`

FTS5 over each file's tokenised source, **plus a separate path inverted index**.

A file scores the summed IDF of the anchors it contains. Not a boolean filter:
six anchors at ~14% of files each, barely overlapping, still select 86% of the
repo. A ranked shortlist with a hard cap makes downstream cost a number you
choose rather than one the vocabulary produces.

Three mechanisms exist because summed IDF alone loses the right file:

| mechanism | fixes |
|---|---|
| `path_weight` (default 1.0) | a path match is worth double a body mention. `components/hardware/__init__.py` scored the same as 330 files that say "hardware" once |
| reservation (`--reserve-frac`) | guarantees slots to rare anchors, pools ordered by **share** of score, not total score |
| `pin_files` / `_graph_expand` | admits files the lexical route cannot reach at all |

> Measured: `path_weight` took vague-style file-gate losses from **4 to 1**.
> The reservation, ablated separately, contributed **nothing on top of it** —
> both target the same failure and the path weight reaches it first.

### [3] Rendering — `build_index`

Python's `ast`, per function, into English prose plus a context header carrying
the repo path and enclosing class. The header matters: 200 Home Assistant
`async_setup_entry` functions render almost identically, and the only token
saying which is meant — `insteon` — appears nowhere else.

Module-level assignments also become units (`data_units_for_source`), so
`RPC_SENSORS[calibration]` is retrievable. Dicts with string keys split
entry-by-entry.

### [4] Function gate — `FunctionGate.survivors_by_name`

FTS5 over per-function keyword bags built by the **Rust** extractor
(`c2e_extract`), which is parser-free and processes the whole repo in seconds.
Bags contain: the declaration name (never stopworded, never capped), the
**file path words** (same treatment), then body identifiers up to
`MAX_KEYWORDS = 16`.

> The path was missing here until 2026-08-28 and it was the single largest
> defect found. Five of twenty realistic-phrasing cases died with
> `terms it hit: (none — cannot match)` while the user had typed `zha`,
> `websocket` and `api` — all three in the file's path. Fixing it moved all
> five to **rank 1**. `FunctionGate.SCHEMA` 2 → 3 forces the rebuild.

Two escape hatches keep this from being a hard filter:

- **admit floor** (`--admit-top 50`): every unit from the N best-ranked files
  survives, matched or not, scored *below* everything that matched so the cap
  evicts them first.
- **forced admission**: files admitted by a non-lexical route (plan prior,
  graph votes) bypass the keyword filter **and** the cap. They match the words
  no better than before — that is why they needed admitting.

### [5] The three rankers

| ranker | surface | strength |
|---|---|---|
| lexical | English + context, inverted index, ΣIDF | breadth |
| structural | name, literals, operators, path, shape | **best single ranker in every recent run** |
| vector | MiniLM over sliding windows, max-pooled | paraphrase |

Weights for structural: `name 3.0, literal 2.5, operator 2.0, path 2.0,
shape 1.5, ident 1.0`.

Vector queries are standardised per query before max-pooling (`_pool_queries`),
so a hypothesis matching everything contributes no discrimination instead of
drowning the symptom.

> **They are not independent.** All three read the same rendered English from
> the same renderer, so they go blind together and fusion averages three copies
> of one mistake. That is why RRF/CombSUM/min-rank land within a rank or two of
> each other on nearly every case, and why `c2e_graph` and git evidence exist —
> to introduce evidence that does not come from the renderer.

### [6] Boosts

- `prior_boost(ranking, prior, floor)` — multiplicative file prior,
  **most-specific-key-wins**. Floor 0.85: at 0.25 a wrong prior measured 20×
  worse.
- `auto_prior` — derives a prior from the anchors themselves. An anchor that
  names a directory boosts that directory. No model, no plan. Own floor (0.6)
  because an anchor matched against a directory that exists is wrong far less
  often than a model's guess.
- `link_boost` — carries a data unit's score to the code it names, damped by
  `1/sqrt(references)`.
- `c2e_graph` — import edges plus call edges where the callee name is unique
  repo-wide, propagated over hops with `1/sqrt(degree)` normalisation.
- `GitEvidence` — churn and recency from `git log`. **Committed history only**:
  the harness plants bugs in the working tree, so reading mtimes or
  `git status` reads the answer key.

### [7] Fusion

Four, computed together because the expensive stage has already run: RRF k=60,
RRF k=1, CombSUM, min-rank. Keyed on `(file, qname)` — `shuffle` occurs in 21
files in ha_core, so keying on the bare name silently merged distinct functions.

---

## 4. What is on disk

| file | size | invalidates on |
|---|---|---|
| `.c2e_*.db` file gate | 48 MB | file mtime + size |
| `.c2e_*.db` function gate | 116 MB | `FunctionGate.SCHEMA` (now **3**) |
| `.c2e_*.db` vector cache | 238 MB | model name, sequence length, chunk text |
| `.c2e_*.db` graph | — | `c2e_graph.SCHEMA` + file set digest |
| `.c2e_*.db` lexicon | — | `c2e_lexicon.SCHEMA` |

Bump the SCHEMA whenever the **producer** changes, not just the table shape.
The index is a cache of that producer's output, and a stale row is
indistinguishable from a genuine non-match — the failure is silent and looks
exactly like the bug it hides.

---

## 5. The evaluation harness, and every way it has lied

`plant_bugs.py` injects one-line bugs of seven kinds, records the ground truth,
and generates the symptom in four styles. `c2e_eval.py` measures recall@k and,
critically, **attributes each miss to a stage** (`in_files` / `in_units` /
`lost_at`) so a loss points at exactly one component.

This harness has produced wrong numbers four separate times. Every one is now
detected and printed:

1. **`terse` symptoms contain the target's function name.** `f"{feat} on my
   {comp} {what}"`. The 45% recall@1 that steered weeks of decisions was
   scoring a question carrying its own answer. `qname_leak` now reports it per
   style and the eval prints a banner. Path words are excluded — a user really
   does say "binary sensor".

2. **HYDE `queries` are built from the function name, in every style.**
   `HYDE[kind].format(feat=<the target's own name>)`, fed straight to the
   vector and lexical rankers. 20 of 20. A `vague` run printed "blind" while
   the name went in through `queries`. **`--no-hyde` is the only configuration
   whose numbers describe retrieval.**

3. **One sentence per bug kind.** Seven distinct phrasings, forever.
   `make_plans.EFFECT_TERMS` keys on substrings of those exact strings and
   `llm_expand.py` is a lookup table for the twenty they produce. Four wordings
   per kind now; index 0 is the original so `--phrasing legacy` reproduces old
   runs.

4. **`--seed 7` always.** Same twenty bugs, every run, for days.
   `run_holdout.bat` runs seed 91 with varied wording as a held-out set.

There is also a leak in the *environment*: after `plant_bugs --revert`, the
planted file is the only one in its component with a changed mtime. A directory
listing hands over the answer in a column nobody thinks of as data.

---

## 6. Measured results

Style `user`, 20 cases, fused RRF, **with the `queries` leak still present** —
so read these as upper bounds:

| | before 2026-08-28 | after |
|---|---|---|
| recall@1 | 35% | 55% |
| recall@5 | 55% | 80% |
| recall@10 | 60% | 85% |
| never reached the ranker | 7 | 2 |

Excluding the five cases whose symptom still leaks qname words: **53 / 73 / 80**.

Cost, same 20 cases:

| `--max-files` | files | units | median |
|---|---|---|---|
| 400 | 600 | 14,529 | 5.8s |
| 2000 | 2,295 | 40,930 | 12.9s |
| off | 15,831 | 140,818 | 39.8s |

---

## 7. Known limits

**The recall ceiling is set by the gates, not the rankers.** Every miss in
recent runs is either a gate deletion or one survivor ranked just outside 100.
Those need opposite fixes: removing gates fixes the first and makes the second
harder.

**Cause and symptom live in different vocabularies.** The user describes an
*effect* ("off by one, skips the boundary one"); the corpus is indexed by
*content*. `HomeAssistantView.json` produces an off-by-one and says nothing
about off-by-one, while a slicing utility that literally discusses boundaries
matches four terms and is not the bug. **High word-overlap is weak evidence of
being the cause and decent evidence of being a red herring.** This is why
`path_weight` helped so much — `zha`, `netatmo` say *where*, not *what
happened*, and location survives the vocabulary gap.

**The synonym stage has been a silent no-op since it was written.**
`expand_terms` calls `thinking.synonyms.expand(word)`, but that function takes
an *iterable of terms* — and a `str` is an iterable of `str`, so `"insteon"`
iterates into letters and returns empty with no exception. `thinking.thesaurus`,
whose signature actually matches, is never reached because the loop breaks on
the first module that imports. Even fixed, `THESAURUS` has 50 keys and they are
all security/persistence vocabulary. `c2e_lexicon` (`--expand`) is the
replacement: the same mapping mined from the repo's own docstrings.

**Versus agentic search.** `rg` over this corpus takes ~0.1s, so nothing is
gained by indexing at this scale, and a model picks better patterns than an IDF
anchor selector. What c2e buys is ~6s at zero tokens, determinism, and an
`EXPLAIN` trace naming the stage that lost a case. Its structural weakness is
that a gate's decision is final, where a model that greps badly simply greps
again. **The strongest use is probably as a cheap prior handed to an agent —
optimise recall@25–100, not recall@1.**

---

## 8. Flags that matter

Everything below defaults to the old behaviour so each is an ablation, not an
assumption.

| flag | default | what it prices |
|---|---|---|
| `--no-hyde` | off | **the answer leak. Turn it on.** |
| `--style` | terse | `terse` collides with the answer; use `user` or `vague` |
| `--admit-top` | 50 | function-gate admit floor; 0 = old hard filter |
| `--path-weight` | 1.0 | path match vs body mention at the file gate |
| `--reserve-frac` | 0.5 | rare-anchor reservation |
| `--graph-gate` / `--graph-force` | 0 / 40 | structural admission, and how many bypass the function gate |
| `--auto-prior` | 0 | anchor-derived folder prior at ranking time |
| `--expand` | off | mined vocabulary bridge (`c2e_lexicon`) |
| `--graph-alpha` | 0 | rank propagation over the reference graph |
| `--git-weight` | 0 | churn/recency, evidence not from the renderer |
| `--refit-top` | 0 | refit IDF and standardisation on the shortlist |
| `--no-gate` / `--no-func-gate` | off | the ceiling |
| `--no-vector` | off | drops the only stage needing a model |

Batches: `run_arch.bat` (F0–F6, architecture ladder), `run_gate.bat` (G0–G5,
file gate), `run_ceiling.bat` (C0–C3, is 100@100 reachable),
`run_holdout.bat` (H0–H3, **are we fixing bug finding or these twenty bugs**).

`c2e_doctor.py` checks stale binaries, corpus integrity, git contamination,
renderer agreement, and the **extractor contract** — Rust must not drop a word
Python queries for. `c2e_test.py` is 120 checks; the ones covering a fix also
assert that the *old* behaviour fails them, so no test is vacuous.

---

## 9. Relationship to Aeve's `find_bug`

c2e is a standalone prototype of the retrieval stage. Aeve's `find_bug` tool is
an LLM-called escalation ladder (`localize.cold_locate_and_fix`): cheap
deterministic `ripgrep` + `find_symbol` first, then canonical ranking over those
files, then scoped subagents over a small suspicious set, then ask the user.

c2e is what step (b) of that ladder could become. It is not a replacement for
the ladder, and given §7 it probably should not try to be.
