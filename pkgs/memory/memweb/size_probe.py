"""How big can ONE memory be before it distorts the store?

Nothing in the code caps a memory's size. So the limit is not a constant to
look up, it is the point where a long record starts winning pools it has no
business in -- the scorer pools a record as sum(line scores) / count^0.5, so
the sum grows with length while the divisor only grows with its square root.
A long memory is therefore structurally advantaged, and the question is by
how much.

Bloat records are written in the corpus's OWN vocabulary, not gibberish: a
record of random words would never match anything and would prove nothing.
"""
import json, random, time
import memarch, memweb

D = json.load(open("dev/dev_corpus.json"))
BR = json.load(open("dev_bridge.json"))
SIZES = [200, 800, 3200, 12800, 51200]      # words in the text segment


def vocab():
    ws = []
    for r in D["records"]:
        ws += r["text"].split()
    return [w for w in ws if len(w) > 2]


def bloat(nwords, words, rnd):
    lines = []
    while sum(len(l.split()) for l in lines) < nwords:
        lines.append(" ".join(rnd.choice(words) for _ in range(14)))
    calls = "\n".join("read_file(path='src/%s/%s.py')"
                      % (rnd.choice(["parser", "index", "net"]),
                         rnd.choice(["core", "util", "io"]))
                      for _ in range(max(1, nwords // 200)))
    return "\n".join(lines), calls


def main():
    rnd = random.Random(3)
    words = vocab()
    st = memarch.Store.load("storedev")
    base_post = sum(len(v) for v in st.webs["text"].post.values())
    n_base = len(st.records)

    ids = []
    print("%-9s %8s %9s %9s %9s %8s" % ("words", "tokens", "text KB",
                                        "write ms", "postings", "id"))
    for nw in SIZES:
        text, calls = bloat(nw, words, rnd)
        rid = "BLOAT%05d" % nw
        t0 = time.time()
        st.write(rid, text, calls=calls, tags="bloat filler probe record",
                 active_files=["src/parser/core.py"], prompt_id="pbloat",
                 ts=9999, topic="failure/data-loss", batch_id="bbloat%d" % nw)
        dt = (time.time() - t0) * 1000
        toks = len(memweb.tokenize(text))
        after = sum(len(v) for v in st.webs["text"].post.values())
        print("%-9d %8d %9.1f %9.0f %9d %8s"
              % (nw, toks, len(text) / 1024.0, dt, after - base_post, rid))
        base_post = after
        ids.append(rid)
    st.seal()

    print()
    print("Do they intrude? 30 real queries, pool = whole store, "
          "%d real records + %d bloat" % (n_base, len(ids)))
    print("%-14s %8s %8s %8s %10s" % ("record", "in top10", "in top50",
                                      "in pool", "best rank"))
    for rid in ids:
        t10 = t50 = inp = 0
        best = 10 ** 6
        for i, q in enumerate(D["queries"]):
            rows = st.retrieve(q["q"], bridge_terms=BR[str(i)],
                               keep=len(st.records),
                               active_files=q["active_files"],
                               topic_channel=True, folder_channel=True,
                               attr_w=0.5)
            order = [r for r, _ in rows]
            if rid in order:
                p = order.index(rid) + 1
                inp += 1
                best = min(best, p)
                t10 += p <= 10
                t50 += p <= 50
        print("%-14s %8d %8d %8d %10s"
              % (rid, t10, t50, inp, best if best < 10 ** 6 else "-"))

    #: and what the gold pool costs once they are in the store
    worst = 0
    for i, q in enumerate(D["queries"]):
        rows = st.retrieve(q["q"], bridge_terms=BR[str(i)],
                           keep=len(st.records),
                           active_files=q["active_files"],
                           topic_channel=True, folder_channel=True,
                           attr_w=0.5)
        order = [r for r, _ in rows]
        if q["gold"] in order:
            worst = max(worst, order.index(q["gold"]) + 1)
    print()
    print("pool for 100%% presence WITH the bloat records in the store: %d"
          % worst)


if __name__ == "__main__":
    main()
