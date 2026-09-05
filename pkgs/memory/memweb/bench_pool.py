"""The measurement that matters: POOL FOR 100% PRESENCE.

Retrieval here is admission, not ranking, so hits@K is the wrong number and
reporting it hides the only thing worth knowing -- how small a pool can be and
still contain every answer. This harness reports what the project has always
reported:

    presence        how many golds are anywhere in the union pool
    pool for 100%   the worst gold's position; the pool size that holds them all
    rank@1          how often the gold is first
    median          median position of the gold

An arm that does not reach 20/20 presence has no pool number, because there
isn't one.
"""
import json
import sys
from collections import Counter

import fts
import memweb

ED = json.load(open("eval_data.json"))
CORPUS = sys.argv[1] if len(sys.argv) > 1 else "mem10k"


def positions(web, sc, db, qs, bridges, requires, use_bridge, use_links,
              use_fts):
    keep = web.n_docs
    out = []
    for q, gold in qs:
        qt = memweb.tokenize(q)
        L = {t: 1.0 for t in qt if t in web.df}
        chans = [L]
        if use_bridge:
            B = {t: 1.0 for x in bridges.get(gold, [])
                 for t in memweb.tokenize(x) if t in web.df and t not in L}
            if B:
                chans.append(B)
        pool = memweb.shortlist(web, sc, qt, channels=tuple(chans), keep=keep,
                                follow=None if use_links else 0)
        ids = [p[0] for p in pool]
        if use_fts and requires:
            req = requires.get(gold) or []
            if req:
                c = Counter()
                for g in req:
                    for rid in (fts.survivors(db, [g]) or set()):
                        c[rid] += 1
                #: ALL-BUT-ONE. Strict AND is banned: one plausible-but-wrong
                #: group from the model takes the corpus to zero survivors.
                ok = {rid for rid, n in c.items() if n >= len(req) - 1}
                if ok:
                    ids = [i for i in ids if i in ok]
        out.append(ids.index(gold) + 1 if gold in ids else None)
    return out


def report(name, rows):
    print("=== %s  n=%d" % (name, len(rows[0][1])))
    print()
    print("%-32s %9s %14s %7s %8s"
          % ("configuration", "presence", "pool for 100%", "rank@1", "median"))
    for label, pos in rows:
        got = [p for p in pos if p]
        n = len(pos)
        pres = "%d/%d" % (len(got), n)
        worst = str(max(got)) if len(got) == n else "-"
        at1 = "%d/%d" % (sum(1 for p in got if p == 1), n)
        med = sorted(got)[len(got) // 2] if got else "-"
        print("%-32s %9s %14s %7s %8s" % (label, pres, worst, at1, med))
    print()


def main():
    web = memweb.load_dir(CORPUS)
    sc = memweb.Scorer(web, ctx=1, pool_p=0.5)
    db = fts.build(CORPUS, "/tmp/mem.fts")
    bridges = ED["mem10k_bridge"]

    for title, qkey, rkey in (
            ("PURE VAGUE (no anchor in the question)", "mem10k_q_vague",
             "mem10k_require_vague"),
            ("ANCHORED (one oblique anchor)", "mem10k_q_anchored",
             "mem10k_require_anchored")):
        qs = ED[qkey]
        req = ED[rkey]
        rows = [
            ("query words only",
             positions(web, sc, db, qs, bridges, req, False, False, False)),
            ("+ bridge",
             positions(web, sc, db, qs, bridges, req, True, False, False)),
            ("+ bridge + links",
             positions(web, sc, db, qs, bridges, req, True, True, False)),
            ("+ bridge + links + FTS filter",
             positions(web, sc, db, qs, bridges, req, True, True, True)),
        ]
        report(title, rows)


if __name__ == "__main__":
    main()
