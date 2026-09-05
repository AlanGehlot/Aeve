"""Write all 10,000 memories THROUGH the architecture's write path.

Not "load a flat directory and set some attributes" -- every memory goes in
via `Store.write`: its own temp dictionary, a class assigned from the existing
list, a folder, a batch, an address, then merged into the main dictionary.

THE LABELLER IS THE POINT OF CARE. The first topic experiment was worthless
because the labels were read off the corpus generator, which made the labeller
perfect by construction. Here the labeller sees the memory's TEXT and the
written class descriptions and nothing else. The generator's own domain is
loaded afterwards, and used ONLY to report how accurate the labeller was. It
never reaches the store and never reaches retrieval.
"""
import json
import os
import sys
import time
from collections import Counter

import memarch
import memweb

CORPUS = sys.argv[1] if len(sys.argv) > 1 else "mem10k"
OUT = sys.argv[2] if len(sys.argv) > 2 else "store10k"
TREE = json.load(open("topic_tree.json"))


def read_corpus(path):
    out = []
    for name in sorted(os.listdir(path)):
        p = os.path.join(path, name)
        if not os.path.isfile(p):
            continue
        raw = open(p, encoding="utf-8", errors="replace").read()
        summary = tags = ""
        for ln in raw.splitlines():
            k, _, v = ln.partition(":")
            key = k.strip().strip("*#").lower()
            if key == "summary" and not summary:
                summary = v.strip()
            elif key == "tags" and not tags:
                tags = v.strip()
        out.append((os.path.splitext(name)[0], raw, summary, tags))
    return out


def main():
    st = memarch.Store()
    for path, desc in TREE.items():
        st.topics.ensure(path, desc)
    #: the class index is built from the DESCRIPTIONS before a single memory
    #: is written -- the labeller has to have something to assign against, and
    #: what it assigns against must be prose someone wrote, not members.
    st.topics.build()
    leaves = [p for p in TREE if "/" in p]

    def labeller(text, tags, existing):
        landed = {t: 1.0 for t in memweb.tokenize(text + " " + tags)
                  if t in st.topics.web.df}
        ranked = [(p, s) for p, s in st.topics.rank(landed, keep=3)
                  if p in TREE]
        if not ranked:
            return [memarch.GENERAL]
        best = ranked[0][1]
        #: MANY-TO-MANY. A memory that plausibly belongs to two classes is
        #: filed under both, because a record reachable from either is what
        #: makes a class usable at all -- straddling is the normal case, not
        #: the exception.
        keep = [p for p, s in ranked[:2] if s >= 0.7 * best]
        deep = [p for p in keep if "/" in p]
        return deep or keep

    st.topic_labeller = labeller

    recs = read_corpus(CORPUS)
    #: WRITE EVENTS, not one batch per memory. A batch whose cardinality is
    #: 1.00 is a synonym for the record: nothing is shared, `prompt_id` groups
    #: nothing, and the reason the batch exists is never exercised. Runs of
    #: one to five consecutive memories share an event, and because these
    #: memories touch no files each still lands in the folder of its OWN
    #: class -- one event can produce memories about different things.
    import random as _r
    rnd = _r.Random(7)
    groups, i = [], 0
    while i < len(recs):
        k = rnd.choice([1, 1, 2, 2, 3, 3, 4, 5])
        groups.append(recs[i:i + k])
        i += k
    of_batch = {}
    for gi, g in enumerate(groups):
        for rid, *_ in g:
            of_batch[rid] = "b%05d" % (gi + 1)

    t0 = time.time()
    novelties = []
    for rid, raw, summary, tags in recs:
        #: the record's own file is the text segment, exactly as the flat
        #: corpus had it, so nothing about the CONTENT changes -- only where
        #: it is stored and what is indexed alongside it.
        _, nov = st.write(rid, raw, tags=tags, kind="note",
                          batch_id=of_batch[rid],
                          prompt_id="p" + of_batch[rid][1:], ts=int(rid))
        novelties.append(nov)
    t_write = time.time() - t0
    st.seal()
    t_total = time.time() - t0

    wt = st.webs["text"]
    print("WROTE %d memories through the write path" % len(st.records))
    print("  write        %.1f s  (%.2f ms per memory)"
          % (t_write, 1000.0 * t_write / len(recs)))
    print("  seal         %.1f s" % (t_total - t_write))
    print("  postings     %d over %d tokens" % (
        sum(len(v) for v in wt.post.values()), len(wt.df)))
    print("  addresses    %d" % len(wt.addr))
    print("  batches      %d write events, %.2f memories each"
          % (len(st.batches), len(st.records) / max(1, len(st.batches))))
    print("  folders      %d" % len(st.by_folder))
    top2 = sorted(st.by_folder.values(), key=len, reverse=True)[:2]
    print("  folder skew  top-2 hold %.0f%% of the corpus"
          % (100.0 * sum(len(x) for x in top2) / len(st.records)))
    print("  classes      %d used of %d defined"
          % (sum(1 for t in st.topics.topics.values() if t.members), len(TREE)))
    print("  multi-class  %d memories in more than one class"
          % sum(1 for r in st.records if len(st.topics.of[r]) > 1))
    print("  novelty      median %.2f" % sorted(novelties)[len(novelties) // 2])

    #: ----- the labeller's own accuracy, measured and never used -----------
    gen_domain = {}
    for rid, raw, summary, tags in recs:
        gen_domain[rid] = tags.split()[0] if tags else "?"
    tops = sorted({p for p in TREE if "/" not in p})
    #: the class tree was written without seeing the generator, so its names
    #: are not the generator's names. The mapping is decided by majority vote
    #: ONCE, then scored -- that is a generous reading, and it is stated.
    vote = {}
    for rid in st.records:
        for path in st.topics.paths_of(rid):
            top = path.split("/")[0]
            vote.setdefault(top, Counter())[gen_domain[rid]] += 1
    best_map = {t: c.most_common(1)[0][0] for t, c in vote.items()}
    hit1 = hitany = 0
    for rid in st.records:
        paths = st.topics.paths_of(rid)
        got = [best_map.get(p.split("/")[0]) for p in paths]
        if got and got[0] == gen_domain[rid]:
            hit1 += 1
        if gen_domain[rid] in got:
            hitany += 1
    n = len(st.records)
    print()
    print("LABELLER ACCURACY against the generator's own domain")
    print("  top-1 class  %d/%d  %.1f%%" % (hit1, n, 100.0 * hit1 / n))
    print("  any assigned %d/%d  %.1f%%" % (hitany, n, 100.0 * hitany / n))
    print("  (mapping class->domain by majority vote; generous, and it is")
    print("   the number the whole class design rests on)")

    st.save(OUT)
    print()
    print("saved to %s/" % OUT)


if __name__ == "__main__":
    main()
