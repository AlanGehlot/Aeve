"""The pooling exponent is the lever.

A record is pooled as sum(line scores) / count^p. With p=0.5 the sum grows
with length and the divisor only with its square root, so score rises roughly
as sqrt(length): a record 100x longer scores about 10x higher for no better
reason than being longer. p=1.0 is the mean and is length-neutral.

p=0.5 was chosen on a corpus of uniform-length records, where it could not
show. This measures what it costs once one record is not uniform.
"""
import json, random
import memarch

D = json.load(open("dev/dev_corpus.json"))
BR = json.load(open("dev_bridge.json"))
WORDS = [w for r in D["records"] for w in r["text"].split() if len(w) > 2]


def run(p, nwords):
    rnd = random.Random(11)
    st = memarch.Store.load("storedev", pool_p=p)
    if nwords:
        lines = []
        while sum(len(l.split()) for l in lines) < nwords:
            lines.append(" ".join(rnd.choice(WORDS) for _ in range(14)))
        st.write("PROBE", "\n".join(lines),
                 calls="read_file(path='src/parser/core.py')",
                 tags="probe filler record",
                 active_files=["src/parser/core.py"], prompt_id="pprobe",
                 ts=9999, topic="failure/data-loss", batch_id="bprobe")
    st.seal()
    t10 = t1 = worst = 0
    ok = 0
    for i, q in enumerate(D["queries"]):
        rows = st.retrieve(q["q"], bridge_terms=BR[str(i)],
                           keep=len(st.records), active_files=q["active_files"],
                           topic_channel=True, folder_channel=True, attr_w=0.5)
        order = [r for r, _ in rows]
        if "PROBE" in order:
            k = order.index("PROBE") + 1
            t10 += k <= 10
            t1 += k == 1
        if q["gold"] in order:
            ok += 1
            worst = max(worst, order.index(q["gold"]) + 1)
    return t10, t1, worst, ok


print("%-6s %-9s %10s %10s %12s %10s"
      % ("pool_p", "probe", "in top10", "at rank 1", "gold pool", "presence"))
for p in (0.5, 0.65, 0.8, 1.0):
    a, b, w, ok = run(p, 0)
    print("%-6.2f %-9s %10s %10s %12d %8d/30" % (p, "none", "-", "-", w, ok))
    a, b, w, ok = run(p, 3200)
    print("%-6.2f %-9s %10d %10d %12d %8d/30" % (p, "3200w", a, b, w, ok))
