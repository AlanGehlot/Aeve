"""REGRESSION: memarch must reproduce flat memweb exactly on the flat corpus.

If the architecture changed a single position on the corpus and queries that
every existing number was measured on, then the numbers in README.md no longer
describe the code, and nothing measured afterwards can be compared to anything
measured before. This runs first for that reason.

The comparison is ORDER OF IDS, not just recall: a rebuild that keeps recall
while shuffling ranks has still changed the system.
"""
import json
import sys
import time

import fts
import memarch
import memweb

CORPUS = sys.argv[1] if len(sys.argv) > 1 else "mem10k"
ED = json.load(open("eval_data.json"))


def gold_of(q):
    return q["gold"] if isinstance(q, dict) else None


def run_flat(web, sc, question, bridge):
    qt = memweb.tokenize(question)
    L = {t: 1.0 for t in qt if t in web.df}
    B = {t: 1.0 for w in bridge for t in memweb.tokenize(w)
         if t in web.df and t not in L}
    return [r[0] for r in memweb.shortlist(web, sc, qt, channels=(L, B),
                                           keep=KEEP)]


def run_arch(st, question, bridge):
    return [rid for rid, _ in st.retrieve(question, bridge_terms=bridge,
                                          keep=KEEP)]


KEEP = 30

print("building flat memweb ...")
t0 = time.time()
web = memweb.load_dir(CORPUS)
sc = memweb.Scorer(web, ctx=1, pool_p=0.5)
t_flat = time.time() - t0

print("building memarch ...")
t0 = time.time()
st = memarch.from_flat_dir(CORPUS)
t_arch = time.time() - t0

print("records  flat %d   arch %d" % (web.n_docs, st.webs["text"].n_docs))
print("tokens   flat %d   arch %d" % (len(web.df), len(st.webs["text"].df)))
print("lines    flat %d   arch %d" % (len(web.lines), len(st.webs["text"].lines)))
print("links    flat %d   arch %d" % (len(web.links),
                                      sum(1 for r in st.records.values() if r.links)))
print("build s  flat %.1f  arch %.1f" % (t_flat, t_arch))
print()

sets = [("vague", "mem10k_q_vague", "mem10k_bridge"),
        ("anchored", "mem10k_q_anchored", "mem10k_bridge"),
        ("outcome", "mem10k_q_outcome", "mem10k_bridge")]

total = same = 0
for label, qkey, bkey in sets:
    qs = ED[qkey]
    bridges = ED[bkey]
    ident = 0
    first_diff = None
    for i, q in enumerate(qs):
        question, gold = q[0], q[1]
        br = bridges.get(gold, [])
        a = run_flat(web, sc, question, br)
        b = run_arch(st, question, br)
        total += 1
        if a == b:
            ident += 1
            same += 1
        elif first_diff is None:
            first_diff = (i, a[:6], b[:6])
    print("%-9s identical order %2d/%2d" % (label, ident, len(qs)))
    if first_diff:
        print("          first divergence q%d" % first_diff[0])
        print("            flat %s" % first_diff[1])
        print("            arch %s" % first_diff[2])

print()
print("TOTAL identical %d/%d" % (same, total))
