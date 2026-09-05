# memweb — token web + scorer for MEMORIES

Separate from `c2e_index` on purpose. That one is the code index; its unit is a
function, its `whole` link is snake_case→identifier, its `oddity` is syntactic.
Memories are prose records: the unit is the RECORD and most identifiers are
gone. Tuning the code scorer until memories retrieve well would move numbers
the bug benchmark reads, so this has its own knobs and the engine imports none
of it.

## What is carried over (the method, not the constants)

* dictionary built FROM THE CORPUS, not the query
* sliding window of n terms over every record (`Web.window`, tokens not lines)
* score the small unit (line), POOL into the big one: `sum / count^p`
* a gate is fatal, a bonus is not — generation may reorder, never admit

## Measured (12 queries, 125 written memories)

```
                                       top1 top5 top10   +bridge
best-line only (p=1, no ctx, no boiler)   6    9     9     9 10 11
+ pooling p=0.5                           7    9     9    10 11 11
+ runs (ctx=1)                            7    9     9    10 11 11
+ boiler                                  7    9     9    10 11 11
BM25 same tokenisation                    6    8    10       —
```

Pooling earns its place (+1 top1, with and without the bridge). Runs and
boiler are neutral at n=12 — the noise floor is 1, so they are kept as
parameters and not claimed as wins.

## Local window expansion does NOT work on prose — measured

`Web.expand` walks one step out from each query token and admits rare company.
Swept `gen_cap` 0 / 0.25 / 0.5 / 1.0 on both corpora: never better than off,
worse at 1.0. The reason is not tuning. A query misses a memory because its
words are ABSENT from the corpus, not because they have the wrong neighbours,
and a corpus dictionary can only relate words the corpus already has. That is
failure mode (b), and the one thing that fixed it is the bridge: 7 → 10 top1.

## The transcript corpus cannot test any of this

`memtest3` (120 records from the real session transcript) scores 1/8 for this
scorer and 2/8 for BM25 — measured ceiling, not scorer quality: per query, the
gold record shares a median of ~0–1 rare tokens with the query, and those are
`than`, `were`. No lexical method can pass. The cause is the write path:
summaries are raw user turns and tags were frequency-extracted from the
memories themselves. Prompts to redo it properly sit unused at
`memtest3/wp_*.txt`.

## As a FILTER, not an answer (measured)

The shortlist is admission, not ranking — a question can need several
memories. `shortlist()` runs each view of the query as its own channel and
UNIONS the pools, then emits `id | tags` only; bodies are fetched by id when
the model asks.

```
>=1 gold present in the pool     K=5   K=10  K=20  K=30
query tokens only               9/12   9/12  10/12 10/12
+ local generation (union)      9/12   9/12  10/12 10/12
+ bridge (union)               12/12  12/12  12/12 12/12
local generation alone          1/12   2/12   3/12  6/12
```

Full recall at the SMALLEST pool tested, and the payload is ~56 tokens per
query. Merging channels into one score instead of unioning them reaches 9/12
at K=5: a channel with many weak tokens drowns the channel with one right one.

Local generation is still not a recall channel — 1/12 alone at K=5, and it
adds nothing to the union. Same reason as before: it can only relate words the
corpus already holds.

## At scale — 10,000 memories, 20 vague queries, ONE right answer each

Corpus: `gen10k.py`, ten unrelated domains so document frequency means
something, every record carrying one specific anchor (a place, a person, a
date) because a record that is not unique cannot be the answer to anything —
the first draft made 5,971 duplicate summaries out of 10,000 records.

Bridge terms were written from the QUERY text alone, never from the target,
and contain no anchor word: a model translating a question has world
knowledge, not the corpus.

```
                 @1     @5     @10    @20    @50
-- pure vague, no anchor in the question --
bm25            1/20   2/20   7/20   7/20  11/20
query only      0/20   2/20   4/20   6/20  10/20
+ generation    0/20   1/20   2/20   4/20   7/20
+ bridge        0/20  10/20  12/20  15/20  19/20
+ gen + bridge  0/20   6/20  11/20  12/20  17/20

-- same questions with one oblique anchor ("back when we were at the old place") --
bm25            7/20  12/20  12/20  14/20  15/20
query only      4/20  12/20  13/20  13/20  15/20
+ generation    4/20  10/20  12/20  13/20  14/20
+ bridge        4/20  16/20  17/20  19/20  20/20
+ gen + bridge  4/20  11/20  16/20  17/20  19/20
```

Payload at K=20 is ~273 tokens of `id | tags`. One fast bridge call plus that
is the whole retrieval budget against 10,000 records.

**Generation subtracts at every K, on both query sets.** It is not a filter
either. Adding it to the bridge union costs 4 at K=5 and 3 at K=20.

**A pure vague question does not identify one memory, and that is not a
retrieval failure.** Dozens of records legitimately answer "the chair that
showed up broken and the money took ages"; only the anchor separates them.
`@1` is therefore the wrong target — the shortlist is the product, and the
model picks by id.

Ordering the union by max score instead of interleaving trades @5 for @1
(vague: 10→9 at K=5, 0→4 at K=1) and is a wash by K=20. Interleave is kept.

## Negative filter (SQLite FTS5) on top of the pool

`fts.py`. The pool is small but its contents are not noise — on this corpus
they are fifteen office chairs that all arrived damaged. Ranking cannot
separate them because nothing in the ranked evidence does. An exclusion can,
if there is a fact to exclude on.

`require` is a list of DISJUNCTIONS — each group is "the record must contain
one of these" — written by the same cheap call that writes the bridge, from
the question's own text.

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

**Strict AND is disqualified.** One plausible-but-wrong group — the kind a
fast model emits routinely — and the corpus goes to zero survivors and the
answer is gone in 20 cases out of 20. A gate is fatal, and this one is fatal
on the model being slightly wrong, which is the normal case.

**All-but-one is free.** It costs nothing when the groups are clean (78→70
vague, 43→9 anchored) and it absorbs the bad group completely: 20/20 survival,
and the pool lands exactly where the clean strict filter did. Robustness is
bought with almost no reach.

Ordering the filtered pool costs nothing extra: the scorer already ran.

## Links — an injected id, not a derived one

`Links: 00042 00317` in the record. `Web.links` reads it; `shortlist()` adds
the linked records as their OWN channel, and **follows them by default** —
`follow=0` exists only for the ablation, entering at the
position their namer earned — they have no score of their own. Union
discipline as everywhere else: it can add, never displace, never exclude.

A written link is a fact no amount of reading the text recovers. Two records
in one thread often share almost no vocabulary, because the second is about
what HAPPENED and the first about what was described.

Measured on the hard case — question describes the EVENT, the answer is the
linked OUTCOME (20 threads, 10,020 records):

```
            @5     @10    @20    @50    pool for 100% presence
follow=0   0/20   0/20   0/20   1/20          2943
follow=1  14/20  19/20  20/20  20/20            12
follow=2  14/20  19/20  20/20  20/20            12
```

0/20 to 20/20 at K=20, and the pool for full presence falls 245×. This is the
case no lexical or vector method reaches, because the answer genuinely shares
no words with the question. `follow=2` adds nothing here only because each
record carries one link.

On the easy case (question worded like the outcome) links still help: pool for
100% presence 77 → 6.

## Cost

```
scorer          479 ms/query, 40,120 lines, 10,020 records (Python, unported)
index           9 MB pickled
payload         ~1,025 tokens (vague, pool 78) / ~582 (anchored, pool 43)
model calls     one, cheap: bridge terms + require groups
```

## LoCoMo — a public benchmark, measured as retrieval

`locomo_bench.py`. LoCoMo's headline numbers are end-to-end answer accuracy,
which measures retrieval, generation and an LLM judge at once. Its `evidence`
field names the exact dialogue turns supporting each answer, so the retrieval
half can be measured alone with no model in the loop. One record = one
dialogue turn. Category 5 (adversarial) excluded.

Full set, 10 conversations, 1,536 questions:

```
method     R@2    R@5    R@10   R@20   R@50    any@10  any@50
bm25      0.322  0.435  0.511  0.583  0.679    0.567   0.747
memweb    0.304  0.418  0.502  0.581  0.679    0.557   0.749
```

**A tie, and a predictable one.** LoCoMo records average 1.28 lines, so
pooling, runs and boiler — everything memweb adds over BM25 — have nothing to
work on. The scoring machinery is not being exercised, and it should not be
credited or blamed here.

Stratified 60-question sample (15 per category) with bridge terms written from
the question text alone:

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

The bridge is worth +0.23 recall@50 and +0.28 any@50 over BM25, and it nearly
doubles multi-hop recall@10 — the category the published work calls the
binding constraint. It COSTS recall at K=2, because unioning channels dilutes
the very top; if the consumer takes two records, do not union.

Caveats that matter: 60 questions; the bridge terms were written by a strong
model, and a cheap fast one will do worse; multi-hop at 0.297 is better than
0.156 but still low in absolute terms.

### Links made mandatory — re-measured

A written link is not a hint to be enabled. It is the only statement in the
store that two records belong to one thread, and the record it names is
routinely one that shares no vocabulary with the question. So it is followed
by default; `follow=0` remains for ablation only. A store with no links is
unaffected — `web.links` is empty and it costs one dict lookup.

```
task (10,020 records)                links off   MANDATORY   pool for 100%
question = EVENT, answer = OUTCOME    0/20 @20   20/20 @20    2943 -> 12
question worded like the outcome     19/20 @20   20/20 @20      77 -> 6
original single-memory task          13/20 @20   15/20 @20      92 -> 53
```

It helps on every task and hurts on none. LoCoMo re-run is byte-identical
(no written links in that data), which is the no-op case behaving.

**Derived links are not the same thing.** Linking every LoCoMo turn to its
neighbours made retrieval WORSE (any@10 65% -> 62%, no gain at 50). A link
earns its place by being written, not inferred — the same result expansion
keeps giving.

## Co-activation links — written by retrieval, at write time

`coactivation_links()`. A link is not sequence and not similarity. When a
memory is written the store retrieves what is relevant to it — from anywhere
in the history, a thousand records back if that is where it is — and whatever
came back was in play for that turn. That is what gets linked, both ways.
Nothing reads the future: record i may only link to records written before it.

Measured on LoCoMo (9 conversations, 60 questions, links built at per=1/2/3):

```
                        any@5   any@10  any@20  any@50
no links                33/60   39/60   45/60   52/60
co-activation links     33/60   39/60   45/60   52/60
```

**No effect, at any link density or any reserved budget share.** The diagnosis
is not that links are wrong; it is what these particular links were built
from. Following them adds 153 records per query, a linked record is evidence
in 11 of 60 queries — and in every one of those the scored pool had already
found it. Of the 8 complete misses, links from the top 5, 10 or 20 scored
records rescue **none**; only following all 50 rescues 2.

The reason: the retrieval that WROTE these links was the bare lexical scorer
over the record's own tokens. So a link points at what the scorer would rank
highly anyway. It is a cache of the scorer's own opinion, and caching an
opinion adds no information to it.

That is the difference from the 10k corpus, where the links were written from
actual thread membership and took the event→outcome task from 0/20 to 20/20.
A link is worth following in proportion to how much the retrieval that created
it knew that the scorer does not: written by a bridge-driven or model-decided
retrieval, it carries information; written by the same lexical pass that runs
at query time, it carries none.

Untested, and the obvious next step: build the links with the bridge in the
loop, which is how a real write path would do it.

## Rust port

`memweb_rs/` — zero dependencies. Verified identical to the Python on 10,020
records: same records, lines, tokens, postings, tags and links; 40
single-channel query runs with **0 order mismatches** and a worst score
difference of **5.3e-15**.

```
                      python      rust    speedup
index build           3906 ms    251 ms     15.5x
score / query        694.5 ms    8.6 ms     80.8x
peak memory             76 MB      9 MB      8.4x
```

Thread count follows the work — `min(cpus, 1 + lines/20000)` — so a small
corpus does not pay to start threads it cannot use.

`expand()` is deliberately not ported: four negative measurements mean porting
it would only make it faster to be wrong. `fts.py` stays Python; it is a thin
wrapper over SQLite's own FTS5.

## Write path — measured

Same 120 records from a real transcript, same 8 queries, only the summaries
and tags rewritten. The rewrite was done by agents that never saw the queries,
so the corpus cannot have been fitted to them.

```
                        @1    @3    @5    @10
OLD  bm25              2/8   2/8   2/8   2/8
     memweb            1/8   1/8   1/8   1/8
     memweb+bridge     1/8   1/8   2/8   3/8
NEW  bm25              2/8   2/8   2/8   2/8
     memweb            0/8   1/8   2/8   4/8
     memweb+bridge     0/8   2/8   3/8   5/8
```

The mechanism is not what was expected. Rare-token overlap between a query and
its gold record *fell* (0.75 → 0.62), so the write path did not make the answer
more reachable — it made the competing records less confusable. BM25, which
cannot use that, did not move at all.

Rules that produced it, in `memtest3/wp_*.txt`: content-shaped not
query-shaped, no constant prefix across summaries, tags from meaning rather
than lifted from the text, one concrete sentence each.

## Reader — end to end on LoCoMo

Retrieve K=10 (memweb+bridge) → answer using ONLY that pool → a separate judge
scores against gold. 60-question stratified sample.

```
CORRECT  33   55.0%
PARTIAL  11   18.3%     main fact right, part of a multi-part gold missed
WRONG     6   10.0%
ABSTAIN  10   16.7%     reader said NOT IN POOL

strict 55.0%   lenient 73.3%   of what it attempted, 66.0% correct

category        n  CORRECT PARTIAL WRONG ABSTAIN
multi-hop      15        3      10     1       1
temporal       15       11       0     1       3
open-domain    15        9       0     2       4
single-hop     15       10       1     2       2
```

Read the multi-hop row carefully: 10 of 15 are PARTIAL, not wrong. The reader
got the main fact and missed the rest, because K=10 held some of the evidence
and not all of it. Those are retrieval failures wearing a reading failure's
clothes, and they are why retrieval and reading must be reported separately.

Retrieval any@10 on this sample was 39/60, so 21 questions had no evidence in
the pool at all. The reader declined on 10 of them and guessed on 11 — it can
partly tell, but not reliably.

This is a real end-to-end number and still not the published LoCoMo protocol:
K is fixed at 10, the judge is an agent, and the sample is 60.
