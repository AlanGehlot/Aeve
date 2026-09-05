"""Where exactly is the crossover, and does SPLITTING fix it?

The architecture already has the answer to a memory that is too big: a write
event may hold several memories. So the test is not only where one record
starts to dominate, but whether the same content, split across a batch,
stops doing so.
"""
import json, random
import memarch, memweb

D = json.load(open("dev/dev_corpus.json"))
BR = json.load(open("dev_bridge.json"))


def vocab():
    ws = []
    for r in D["records"]:
        ws += r["text"].split()
    return [w for w in ws if len(w) > 2]


def make(nwords, words, rnd):
    lines = []
    while sum(len(l.split()) for l in lines) < nwords:
        lines.append(" ".join(rnd.choice(words) for _ in range(14)))
    return "\n".join(lines)


def probe(nwords, split=1):
    rnd = random.Random(11)
    words = vocab()
    st = memarch.Store.load("storedev")
    text = make(nwords, words, rnd)
    lines = text.splitlines()
    per = max(1, len(lines) // split)
    ids = []
    for k in range(split):
        chunk = "\n".join(lines[k * per:(k + 1) * per]) if split > 1 else text
        if not chunk.strip():
            continue
        rid = "P%05d_%02d" % (nwords, k)
        st.write(rid, chunk, calls="read_file(path='src/parser/core.py')",
                 tags="probe filler record", active_files=["src/parser/core.py"],
                 prompt_id="pprobe", ts=9999, topic="failure/data-loss",
                 batch_id="bprobe")
        ids.append(rid)
    st.seal()
    t10 = t1 = 0
    worst = 0
    for i, q in enumerate(D["queries"]):
        rows = st.retrieve(q["q"], bridge_terms=BR[str(i)],
                           keep=len(st.records), active_files=q["active_files"],
                           topic_channel=True, folder_channel=True, attr_w=0.5)
        order = [r for r, _ in rows]
        ranks = [order.index(x) + 1 for x in ids if x in order]
        if ranks and min(ranks) <= 10:
            t10 += 1
        if ranks and min(ranks) == 1:
            t1 += 1
        if q["gold"] in order:
            worst = max(worst, order.index(q["gold"]) + 1)
    return t10, t1, worst


print("ONE record, growing.  30 queries.")
print("%-8s %10s %10s %14s" % ("words", "in top10", "at rank 1", "gold pool"))
for nw in (400, 800, 1200, 1600, 2400, 3200):
    a, b, w = probe(nw, 1)
    print("%-8d %10d %10d %14d" % (nw, a, b, w))

print()
print("SAME 12800 words, split across one write event.")
print("%-8s %10s %10s %14s" % ("pieces", "in top10", "at rank 1", "gold pool"))
for sp in (1, 4, 16, 64):
    a, b, w = probe(12800, sp)
    print("%-8d %10d %10d %14d" % (sp, a, b, w))
