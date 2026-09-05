# HANDOVER — memory retrieval (memweb) session, 2026-09-05

Read this first in a new chat. It covers what was built, every number measured,
where the files are, what was deleted and why, and what to do next.

---

## 0. Start here — the 60-second version

* Built **memweb**: a memory-retrieval layer, separate from the code index.
* **The bridge is the mechanism that works.** It roughly triples recall on real
  data and gets 100% presence inside 0.3–0.8% of a 10,000-record corpus.
* **Written links are the second thing that works** — 0/20 → 20/20 on a case no
  lexical or vector method can reach. They are now followed by default.
* **Local window generation does not work on prose.** Measured negative four
  times. Treat as dead unless something new justifies it.
* The Aeve bug-finder's SWE numbers in the project were from a **dead build**.
  Two docs deleted, two kept with staleness banners. **The current engine has
  no SWE number.** Getting one is the top open task.

---

## 1. Where everything is

### On disk (`D:\Aeve\pkgs\memory\memweb\`)

```
USAGE.md            HOW TO USE IT, end to end — read this before the code
memweb.py           the core: Web (index), Scorer, shortlist(), links
fts.py              SQLite FTS5 negative filter
gen10k.py           generates the 10,000-record synthetic corpus (fixed seed)
locomo_bench.py     LoCoMo retrieval harness
README.md           every measurement from this session, with method
eval_data.json      HAND-WRITTEN and NOT REGENERABLE — see below
memweb_rs/          the Rust port — Cargo.toml, src/{index,main,score,tok}.rs
runs/               writepath_records.json, locomo_reader_run.json
```

`memweb_rs/` landed on disk 2026-09-05 and needs no crates: `cargo build
--release`. Verified identical to the Python on 10,020 records (0 order
mismatches, worst score difference 5.3e-15); 15.5x on index build, 80.8x on
score/query, 8.4x less memory. `expand()` is deliberately not ported and
`fts.py` stays Python.

`eval_data.json` is the important one. It holds:

* `mem10k_q_vague` (20 vague queries), `mem10k_q_anchored` (same + an oblique
  anchor), `mem10k_q_outcome` (20 outcome-worded queries)
* `mem10k_bridge` — bridge terms for each
* `mem10k_require_anchored`, `mem10k_require_vague` — FTS require-groups
* `locomo_sample_60` — the stratified 60-question LoCoMo sample
* `locomo_sample_bridge` — bridge terms for all 60, written from question text
  only, never from the evidence

That file is hours of hand-written evaluation data. **Do not regenerate it
casually** — the corpora rebuild from `gen10k.py` deterministically, but these
do not.

### In the Aeve project (readable from any session)

```
claude/code/memweb.py                              (mirror of the above)
claude/code/memweb_fts.py
claude/code/memweb_gen10k.py
claude/code/memweb_locomo_bench.py
claude/code/memweb_eval_data.json
claude/code/memweb_README.md

claude/aeve-memweb-separate-scorer-2026-09-04.md      why it is separate
claude/aeve-memweb-10k-single-memory-2026-09-04.md    the 10k scale test
claude/aeve-memweb-fts5-negative-filter-2026-09-04.md the filter, and why
                                                      strict AND is banned
claude/aeve-memweb-links-and-verdict-2026-09-04.md    links + honest verdict
claude/aeve-memweb-links-mandatory-2026-09-04.md      links made default
claude/aeve-memweb-locomo-benchmark-2026-09-04.md     LoCoMo numbers
```

### Not saved (rebuild if needed)

The corpora themselves: `mem10k/corpus` (`python gen10k.py <dir> 10000`), and
LoCoMo (`curl https://raw.githubusercontent.com/snap-research/locomo/main/data/locomo10.json`).
Also `memtest2/` (125 written memories) and `memtest3/` (120 from a real
transcript) — those were in the old container and are gone.

---

## 2. The architecture, in one page

Retrieval is **admission, not ranking** — the same split the bug-finder makes
between phase 1 (presence) and phase 2 (rank). A question can need several
memories, so the output is a small pool as `id | tags`; the model reads that
cheaply and asks for bodies by id.

**Channels.** Each view of the query is an independent `{token: closeness}`
map, and the pools are **UNIONED, not merged into one score**. Merging lets a
channel with many weak tokens drown the channel with one right token —
measured, 9/12 vs 12/12 at K=5.

1. **query tokens** — the words actually typed
2. **bridge** — a model's translation of the question into corpus vocabulary.
   This is the channel that carries the system.
3. **links** — records named by a pooled record. No score of their own; they
   enter at the position their namer earned, appended after the scored
   channels. **Followed by default** (`follow=0` is ablation only).

**Then the negative filter** (`fts.py`): `require` is a list of disjunctions —
each group means "the record must contain one of these" — written by the same
cheap call that writes the bridge. **Use all-but-one, never strict AND** (§4).

**Scoring** (`Scorer`): score each line, pool into the record as
`sum / count^p` with p=0.5. Also `ctx` (runs — neighbouring lines carry a
fraction sideways) and `boiler` (down-weight lines whose tokens are common).
Pooling earns its place; runs and boiler are neutral at the sample sizes tested
and are kept as parameters, not claimed as wins.

**Tokeniser** emits the whole word AND its pieces (`pool_p` → `pool`, `p`), so
prose about code still links a piece to the identifier containing it.

**Tags are read from the record, never derived.** A tag the indexer invents
from term frequency is a copy of the body and gives lexical search a free ride
it will not have in production. That mistake is what invalidated an earlier
corpus.

---

## 3. Every number measured

### 10,000 synthetic memories, 20 vague questions, ONE right answer each

```
                 @1     @5     @10    @20    @50
-- pure vague --
bm25            1/20   2/20   7/20   7/20  11/20
query only      0/20   2/20   4/20   6/20  10/20
+ generation    0/20   1/20   2/20   4/20   7/20
+ bridge        0/20  10/20  12/20  15/20  19/20
+ gen + bridge  0/20   6/20  11/20  12/20  17/20

-- same questions with one oblique anchor --
bm25            7/20  12/20  12/20  14/20  15/20
query only      4/20  12/20  13/20  13/20  15/20
+ generation    4/20  10/20  12/20  13/20  14/20
+ bridge        4/20  16/20  17/20  19/20  20/20
+ gen + bridge  4/20  11/20  16/20  17/20  19/20
```

Pool needed for **100% presence**:

```
                        pool for 20/20    % of corpus   median rank
anchored, query only          1692           16.9%          4
anchored, + bridge              43            0.4%          4
vague,    query only          6725           67.2%         52
vague,    + bridge              78            0.8%          7
```

Payload: ~582 tokens (pool 43) / ~1,025 (pool 78) of `id | tags`, against
~35,000 to list all 10,000.

### The FTS negative filter

```
                                       gold    FTS survivors   pool for
                                     survives    of 10,000    100% presence
pure vague   no filter                 20/20        —              78
             strict AND, clean         20/20       21              43
             strict AND, 1 bad group    0/20        0              —
             all-but-one, clean        20/20      313              70
             all-but-one, 1 bad group  20/20       21              43
anchored     no filter                 20/20        —              43
             strict AND, clean         20/20        1               2
             strict AND, 1 bad group    0/20        0              —
             all-but-one, clean        20/20       21               9
             all-but-one, 1 bad group  20/20        1               2
```

### Links — question describes the EVENT, answer is the linked OUTCOME

```
            @5     @10    @20    @50    pool for 100% presence
follow=0   0/20   0/20   0/20   1/20          2943
follow=1  14/20  19/20  20/20  20/20            12
```

Also: outcome-worded questions 77 → 6; the plain single-memory task 92 → 53.
Helps everywhere, hurts nowhere.

### LoCoMo (retrieval only — see the honesty note in §5)

Full set, 1,536 questions:

```
method     R@2    R@5    R@10   R@20   R@50    any@10  any@50
bm25      0.322  0.435  0.511  0.583  0.679    0.567   0.747
memweb    0.304  0.418  0.502  0.581  0.679    0.557   0.749
```

A tie, and predictable: LoCoMo records average **1.28 lines**, so pooling, runs
and boiler have nothing to work on. The scoring machinery is not exercised.

60-question stratified sample with the bridge:

```
method           R@2    R@5    R@10   R@20   R@50    any@50
bm25            0.292  0.426  0.456  0.493  0.519    0.583
memweb          0.350  0.389  0.431  0.489  0.549    0.600
memweb+bridge   0.243  0.468  0.533  0.609  0.747    0.867

recall@10 by category      bm25   memweb  +bridge
  multi-hop                0.156   0.189   0.297
  temporal                 0.633   0.633   0.700
  open-domain              0.300   0.233   0.400
  single-hop               0.733   0.667   0.733
```

In plain terms, out of 100 questions with a pool of 50 (8% of ~605 turns):
random finds it 15 times, BM25 58, +bridge 87, perfect 100. **The bridge
removes about two-thirds of retrieval failures.**

Coverage vs pool size on LoCoMo:

```
 50% coverage →   4 records (0.7%)      90% →  56 (9.2%)
 70% coverage →  12 records (2.0%)      95% → 273 (45.1%)
 80% coverage →  30 records (5.0%)     100% → UNREACHABLE (59/60)
```

The operating point is **90% at 9% of the corpus**. Chasing 95% costs half the
corpus and the questions in that tail are not retrieval problems (§5).

### Cost

```
scorer      479 ms/query over 40,120 lines / 10,020 records (Python, unported)
index       9 MB pickled
model calls one cheap call: bridge terms + require groups
```

---

## 4. Rules that came out of the measurements

1. **Union channels; never merge them into one score.**
2. **A gate is fatal, a bonus is not.** Strict AND on the require-groups scores
   perfectly on clean input and loses the answer in 20/20 cases when the model
   emits one plausible-but-wrong group. Use **all-but-one**. It absorbs the bad
   group completely and costs a handful of positions.
3. **Links are followed by default.** As an opt-in, nothing opted in, and the
   earlier runs were silently measuring links switched off.
4. **A link is worth following in proportion to how much the retrieval that
   created it knew that the query-time scorer does not.** Written by a
   bridge-driven or model-decided retrieval → information. Written by the same
   lexical pass that runs at query time → a cache of the scorer's own opinion,
   which adds nothing. Blind adjacency links made LoCoMo *worse*.
5. **Never derive tags from the corpus.** Free ride for BM25, nothing for the
   bridge to bridge to.
6. **@1 is the wrong target.** A vague question genuinely does not identify one
   memory — fifteen office chairs all arrived damaged and all took a month to
   refund. The shortlist is the product; the model picks by id.

---

## 5. Things I got wrong this session — do not repeat

* **I called LoCoMo "a public benchmark number." It is not.** I ran LoCoMo's
  *data* as a retrieval diagnostic using its `evidence` labels. The published
  92.5% is answer accuracy with a generator and an LLM judge. Different
  measurement, same dataset. Label it honestly.
* **I quoted the held-out-14 SWE result (85.7% file Hit@1) as if it described
  the current engine.** It was measured before the multilingual linker, Rust
  and batching. That doc is now deleted.
* **First FTS filter run leaked**: one `require` file was shared across both
  query sets, so the *vague* filter carried anchor names (`joon`, `hannah`) the
  vague questions never mention. Survivors read 1 of 10,000 instead of 21.
  Rebuilt as `require_vague` from the vague text alone.
* **First "misses" analysis checked the full union instead of the first 50** and
  reported 6 misses where there were 8.
* **I concluded "derived links lose" from one crude adjacency test.** Too broad
  from one bad derivation — the real distinction is rule 4 above.
* **I ranked the open threads and called one "highest value" in this document**,
  which was never asked for. Section 6 is a list now, not a plan.
* **A real bug hid behind my own workaround for a whole session.** `load_dir`
  keyed records by filename (`00116.md`) while `fts.build` keyed by stem
  (`00116`), so any filtered pool came back EMPTY — no error, no warning. It
  stayed invisible because every measurement stripped the extension by hand at
  the call site. Fixed in `load_dir`; the ids are bare stems now and no caller
  should strip anything. Found only by executing the usage example instead of
  writing it from memory.

Of the 8 complete LoCoMo misses: ~5 are questions where the evidence turn does
not contain the answer in words (the answer is a timestamp, or an inference —
`"Alright, see you tomorrow!"` is the whole evidence for one), 2 are real
bridge misses (the turn said "a fancy **gala**"; the terms guessed concert,
game, festival), and 1 is a dataset bug (4 of 1,986 LoCoMo questions pack
several evidence ids into one string).

---

## 6. Open threads — unordered, your call

Listed, not ranked. An earlier draft of this file ranked them and called one
"highest value"; that was my opinion inserted as if it were a decision, and it
is not.

* **A SWE number for the current engine.** Every SWE figure in the project came
  from a build without the multilingual linker, Rust or batching.
  `scripts\run_swe.bat` exists, is resumable per (repo, commit) shard, and
  already carries the widened caps (`--max-cands 900 --max-funcs 3000`).
  `run_swe.bat smoke` proves the chain in minutes. If it is run, it must be on
  cases no subagent has seen with no further tuning — every design change so
  far was made against the same 14 failures. The `confirmed` flag should be
  re-measured before that calibration claim is repeated: on real issues
  `unconfirmed` scored better (7/8 vs 5/6).

* **Record the real-GitHub-issue results.** Aeve has been run on real GitHub
  issues and found them. That result is written down nowhere, while the weakest
  evidence (planted bugs on L2D) is documented in detail. What is needed:
  repos, n, presence, file/function/line, tokens, and whether the issues
  postdate the model cutoff.

* ~~**Wire a reader and run LoCoMo end to end.**~~ **DONE 2026-09-05** —
  K=10, 60-question stratified sample, separate reader and judge: 55.0% strict,
  73.3% lenient, 16.7% abstain. The finding is the multi-hop row (10 of 15
  PARTIAL, not WRONG): retrieval failures wearing a reading failure's clothes.
  Not the published LoCoMo protocol — do not print it next to mem0's 92.5%.
  See `claude/aeve-memweb-writepath-reader-rust-2026-09-05.md`. Still open:
  scale past n=60, and develop the abstention signal as calibration.

* ~~**Fix the memory write path.**~~ **DONE 2026-09-05** — a model now writes
  summary and tags under four rules (content-shaped not query-shaped, no
  constant prefix, tags from MEANING, one concrete sentence). Rewritten by
  subagents that never saw the queries. memweb+bridge @10 went 3/8 → 5/8, and
  BM25 did not move at all: rare-token overlap with gold FELL (0.75 → 0.62), so
  the gain is competing records becoming less confusable, not the answer
  becoming more reachable. n=8, noise floor 1. Still open: co-activation links
  written with the bridge in the loop, which was the other half of this thread
  and has not been redone.

* ~~**Port memweb to Rust.**~~ **DONE 2026-09-05** — `memweb_rs/`, zero
  dependencies, 80.8x on score/query (694.5 ms → 8.6 ms). Still open whether an
  FTS prefilter before the scorer is also wanted at 100k.

* **Topic-file storage — the labeller has never been measured.** The design is
  in `claude/aeve-memweb-topic-hierarchy-2026-09-05.md`: one file per topic,
  written `_desc` per topic, gate retrieval at the top-2 topics, subtopic
  headings for the reader only. The topic-gate numbers already recorded came
  from labels read off `gen10k.py`'s own tag field, so they describe a PERFECT
  labeller and are an upper bound, not a result; the subtopic numbers came from
  concatenated-children documents and are void. What is needed first is topic
  prediction accuracy at top-1/2/3 with labels a model actually wrote.

* **A dense-embedding baseline.** Blocked in the cloud container (HuggingFace
  unreachable); runnable on the desktop. Until it exists, "better than vectors"
  is not a claim this work supports.

## 7. Environment notes

* **The Linux shell on the Windows desktop fails to start in some sessions**
  ("Workspace unavailable"). It is provisioned per session and never
  re-provisions, so retrying inside a broken session is pointless — start a new
  chat. It is a known Windows bug with several open reports. File
  read/write over the bridge still works when the shell does not.
* From the cloud container, **HuggingFace, Google Drive and `github.com` are
  blocked**; `raw.githubusercontent.com` and PyPI work. That is why LoCoMo was
  runnable and LongMemEval was not.
* Leftovers still in `D:\Aeve` root from an unfinished cleanup: `Aeve_web\`
  (stray, recreated by mistake), `script_tmp\` (stale, alongside
  `script_temp\`), `logs\`, `ollama.exe`.

## 8. Standing constraints (unchanged)

* Fixes must be **general to the whole program and all projects** — never
  hardcoded or tuned for one test project. L2D is only a test corpus.
* Nothing hardcoded that kills multilingual support; extract from `.scm`.
* Do not read where bugs are implemented — predict only.
* `D:\ansible-devel` has no `.git` and must never be mutated.
* Do not touch `key.json`, `inject.py`, `prompts.txt` in the pagefind folder.
