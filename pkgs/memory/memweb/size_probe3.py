"""LENGTH or GENERICNESS? The bloat so far was built from the whole corpus's
vocabulary, so it matched a little of everything -- the worst case. A long
memory about ONE thing is a different object. This separates them."""
import json, random
import memarch

D = json.load(open("dev/dev_corpus.json"))
BR = json.load(open("dev_bridge.json"))


def words_all():
    return [w for r in D["records"] for w in r["text"].split() if len(w) > 2]


def words_topical():
    #: one subject's vocabulary only: a long memory that is genuinely about
    #: a single thing, which is what a real long memory looks like.
    r = D["records"][0]
    base = [w for w in (r["text"] + " " + r["tags"]).split() if len(w) > 2]
    return base


def probe(nwords, pool, label):
    rnd = random.Random(11)
    st = memarch.Store.load("storedev")
    lines = []
    while sum(len(l.split()) for l in lines) < nwords:
        lines.append(" ".join(rnd.choice(pool) for _ in range(14)))
    st.write("PROBE", "\n".join(lines), calls="read_file(path='src/parser/core.py')",
             tags="probe filler record", active_files=["src/parser/core.py"],
             prompt_id="pprobe", ts=9999, topic="failure/data-loss",
             batch_id="bprobe")
    st.seal()
    t10 = t1 = worst = 0
    for i, q in enumerate(D["queries"]):
        rows = st.retrieve(q["q"], bridge_terms=BR[str(i)],
                           keep=len(st.records), active_files=q["active_files"],
                           topic_channel=True, folder_channel=True, attr_w=0.5)
        order = [r for r, _ in rows]
        if "PROBE" in order:
            p = order.index("PROBE") + 1
            t10 += p <= 10
            t1 += p == 1
        if q["gold"] in order:
            worst = max(worst, order.index(q["gold"]) + 1)
    print("%-26s %6d %10d %10d %12d" % (label, nwords, t10, t1, worst))


print("%-26s %6s %10s %10s %12s"
      % ("content", "words", "in top10", "at rank 1", "gold pool"))
for nw in (800, 3200, 12800):
    probe(nw, words_all(), "generic (whole corpus)")
for nw in (800, 3200, 12800):
    probe(nw, words_topical(), "topical (one subject)")
