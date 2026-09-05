# memweb — how to use it, end to end

Nothing here is optional unless it says so. The steps are in the order they
must run. Every default named is the measured one.

---

## 0. What you need

`memweb.py` and `fts.py`. Stdlib only — no deps, no model, no GPU. Python 3.

A corpus of memory records, one per file, in a directory. Each record is plain
text. Two fields are read out of it if present:

```
Tags: admin insurance redirected
Links: 00042 00317
```

* `Tags:` is what the model sees in the shortlist. **Write them from the
  concept, never from term frequency over the body** — a derived tag is a copy
  of the body and gives lexical search a free ride it will not have in
  production.
* `Links:` is space- or comma-separated record ids. Write both directions when
  a memory is written (see §6). Absent is fine; the link channel then costs one
  dict lookup and does nothing.

The parser accepts the key with or without markdown decoration
(`Tags:`, `**Tags:**`, `# Tags:`), first match per record wins.

---

## 1. Build the index

```python
import memweb

web = memweb.load_dir("/path/to/corpus")     # calls finish() for you
```

or incrementally:

```python
web = memweb.Web(window=6, min_ctx=2)
for doc_id, text in records:
    web.add(doc_id, text)
web.finish()                                  # REQUIRED — see below
```

**`finish()` is not optional.** It computes `web.top` (tokens in more than 35%
of records) and prunes the window dictionary. Skip it and `expand()` breaks and
`top` does not exist. `load_dir` already calls it; if you build by hand, you
call it.

`window=6` is how many tokens either side the sliding window sees. `min_ctx=2`
drops company seen only once. Both only affect `expand()`, which you probably
are not using (§5).

Cost: ~3.4 s and 9 MB for 10,000 records.

---

## 2. Make the scorer

```python
sc = memweb.Scorer(web, ctx=1, pool_p=0.5)
```

* `pool_p=0.5` — pool a record as `sum(line scores) / count^p`. **Earns its
  place**: +1 top-1 with and without the bridge. `p=0` is sum (longest record
  wins), `p=1` is mean (a one-line record with one lucky token wins).
* `ctx=1` — runs; a scoring line carries a fraction of its neighbours' scores.
  Neutral at the sample sizes tested. Keep it, do not claim it.
* `boiler=True` (default) — down-weight lines whose tokens are common. Also
  neutral so far.
* `min_frac=0.0` — off. It is a **gate**; anything above 0 can delete the
  answer. Leave it alone unless you are ablating.
* `gen_cap=0.5` — only matters if you pass `gen=` (§5).

On a corpus of one-line records (a chat turn per record, say) `pool_p`, `ctx`
and `boiler` all do nothing by construction — there is nothing to pool. That is
why memweb ties BM25 on LoCoMo.

---

## 3. The bridge — this is the step that matters

One cheap, fast model call per query. It produces two things:

```python
bridge_terms = [...]      # words the CORPUS would use for this question
require      = [[...],    # each inner list: "the record must contain one of these"
                [...]]
```

Ask the model to translate the question into the vocabulary the records would
use — not to restate the question. `"the chopping bug that ruined the component
files"` should come back as `truncation, extension, splitext, path, parser`.
Feed it the tags of the last few turns for context.

Without this channel the query's own words need **67% of the corpus** in the
pool for full presence. With it, 0.8%. It roughly triples recall on real data
and removes about two-thirds of retrieval failures.

The require-groups can come from the same call. Only write a group when the
question genuinely asserts it.

---

## 4. Retrieve

```python
qt = memweb.tokenize(question)

L = {t: 1.0 for t in qt if t in web.df}                       # channel 1: the words typed
B = {t: 1.0 for w in bridge_terms                             # channel 2: the translation
     for t in memweb.tokenize(w) if t in web.df and t not in L}

pool = memweb.shortlist(web, sc, qt, channels=(L, B), keep=30)
# -> [(doc_id, tags, score), ...]
```

**Pass the channels separately. Do not merge them into one dict.** `shortlist`
runs each as its own pool and unions them. Merging lets a channel with many
weak tokens drown the channel with one right token — measured, 9/12 vs 12/12
at K=5.

`keep` is per channel, so the returned list can be longer than `keep`. Slice it
to your budget.

Links are followed **by default** (`follow=None` → follow every link a pooled
record declares). Pass `follow=0` only to ablate. Linked records have no score
of their own, so they are appended after the scored channels — they can add,
never displace.

---

## 5. What NOT to use

`web.expand()` and the `gen=` argument to the scorer. The local window
dictionary generates a query's neighbourhood from the corpus.

**It has been measured negative four times** — as a scoring input, as a recall
channel, as a filter, and at 10k scale. It is not a tuning miss: a query misses
a memory because its words are *absent* from the corpus, not because they have
the wrong neighbours, and a corpus dictionary can only relate words the corpus
already holds. Adding it to the bridge union costs 4 at K=5 and 3 at K=20.

It is still built (cheap) in case something later justifies it. Do not put it
in a pipeline.

---

## 6. The negative filter

```python
import fts
db = fts.build("/path/to/corpus", "/path/to/mem.fts")     # once, at index time
```

Then per query, **all-but-one**:

```python
from collections import Counter

c = Counter()
for g in require:
    for rid in (fts.survivors(db, [g]) or set()):
        c[rid] += 1
keep = {rid for rid, n in c.items() if n >= len(require) - 1}

pool = [p for p in pool if p[0] in keep]
```

**Never `fts.survivors(db, require)` — that is strict AND, and it is banned.**
It scores perfectly on clean input and then one plausible-but-wrong group from
the model takes the corpus to zero survivors and loses the answer in 20 cases
out of 20. All-but-one absorbs the bad group completely and costs a handful of
positions: pool for 100% presence 43 → 2 anchored, 78 → 43 vague.

`survivors` returns `None` for an empty requirement — treat that as "no
filter", never as "nothing matched".

---

## 7. Hand the pool to the model

```python
payload = "\n".join(f"{rid} | {tags}" for rid, tags, _ in pool)
```

~73 tokens for 30 records; ~35,000 to list all 10,000. The model reads that and
either answers or asks for bodies by id.

**Do not expect one record.** A vague question genuinely does not identify a
single memory — fifteen office chairs all arrived damaged and all took a month
to refund, and only an anchor separates them. The shortlist is the product.

Operating points measured: **100% presence at 0.3–0.8% of the corpus** on the
synthetic 10k; on real conversation data, **90% coverage at 9% of the corpus**,
and 95% costs 45% — the tail is questions where the evidence contains no words
to match, not retrieval failures.

---

## 8. Writing links (the write path)

When a memory is written, run retrieval for it and link both ways to what came
back:

```python
web.links.setdefault(new_id, []).append(other)
web.links.setdefault(other, []).append(new_id)
```

`memweb.coactivation_links(web, sc, per=2)` does this over a whole corpus in
write order (a record only links to records written before it) — but read the
warning first.

**A link is worth following in proportion to how much the retrieval that
created it knew that the query-time scorer does not.** Links written by the
bare lexical scorer point at what the scorer would rank highly anyway — a cache
of its own opinion, measured as adding nothing on LoCoMo. Links written from
real thread membership took the event→outcome case from 0/20 to 20/20 and cut
the pool for full presence 245×.

So: run the write-time retrieval **with the bridge in it**, or let the model
name the link. Blind adjacency (link every record to its neighbours) made
retrieval *worse*.

---

## 9. Full example

```python
import memweb, fts
from collections import Counter

web = memweb.load_dir("corpus")
sc  = memweb.Scorer(web, ctx=1, pool_p=0.5)
db  = fts.build("corpus", "mem.fts")

def retrieve(question, bridge_terms, require, keep=30):
    qt = memweb.tokenize(question)
    L = {t: 1.0 for t in qt if t in web.df}
    B = {t: 1.0 for w in bridge_terms
         for t in memweb.tokenize(w) if t in web.df and t not in L}

    pool = memweb.shortlist(web, sc, qt, channels=(L, B), keep=keep)

    if require:
        c = Counter()
        for g in require:
            for rid in (fts.survivors(db, [g]) or set()):
                c[rid] += 1
        ok = {rid for rid, n in c.items() if n >= len(require) - 1}
        pool = [p for p in pool if p[0] in ok]

    return "\n".join(f"{rid} | {tags}" for rid, tags, _ in pool[:keep])
```

---

## 10. Benchmarks

```
python gen10k.py <dir> 10000      rebuild the synthetic corpus (fixed seed)
python locomo_bench.py            LoCoMo retrieval, needs locomo10.json
```

LoCoMo data:
`curl -o locomo10.json https://raw.githubusercontent.com/snap-research/locomo/main/data/locomo10.json`

`eval_data.json` holds the hand-written queries, bridge terms and require
groups for both corpora. **It cannot be regenerated** — the corpora can.
