"""The architecture measured on its own terms: POOL FOR 100% PRESENCE.

Read against the 10,000 memories as they are actually stored -- written
through the write path, filed in folders, addressed, classed. Arms are added
one at a time so each line is the previous line plus one mechanism.

An arm that does not reach full presence gets no pool number, because there
isn't one.
"""
import json
import sys
import time
from collections import Counter

import fts
import memarch
import memweb

ED = json.load(open("eval_data.json"))
STORE = sys.argv[1] if len(sys.argv) > 1 else "store10k"
FLAT = sys.argv[2] if len(sys.argv) > 2 else "mem10k"


def positions(st, db, qs, bridges, requires, use_bridge, use_fts, use_topic,
              topic_keep=2):
    keep = len(st.records)
    out = []
    for q, gold in qs:
        br = bridges.get(gold, []) if use_bridge else []
        req = (requires.get(gold) or []) if use_fts else []
        rows = st.retrieve(q, bridge_terms=br, keep=keep,
                           only=({"query", "bridge"} if use_bridge
                                 else {"query"}),
                           topic_channel=use_topic, topic_keep=topic_keep,
                           require=req, fts_db=db if use_fts else None,
                           folder_channel=False, attr_w=0.0)
        ids = [r for r, _ in rows]
        out.append(ids.index(gold) + 1 if gold in ids else None)
    return out


def report(title, rows, n):
    print("=== %s  n=%d" % (title, n))
    print()
    print("%-34s %9s %14s %7s %8s"
          % ("configuration", "presence", "pool for 100%", "rank@1", "median"))
    for label, pos in rows:
        got = [p for p in pos if p]
        pres = "%d/%d" % (len(got), n)
        worst = str(max(got)) if len(got) == n else "-"
        at1 = "%d/%d" % (sum(1 for p in got if p == 1), n)
        med = sorted(got)[len(got) // 2] if got else "-"
        print("%-34s %9s %14s %7s %8s" % (label, pres, worst, at1, med))
    print()


def main():
    t0 = time.time()
    st = memarch.Store.load(STORE)
    t_load = time.time() - t0
    wt = st.webs["text"]
    print("store %s: %d memories, %d folders, %d classes, %d postings, "
          "loaded in %.1f s"
          % (STORE, len(st.records), len(st.by_folder),
             sum(1 for t in st.topics.topics.values() if t.members),
             sum(len(v) for v in wt.post.values()), t_load))
    #: the FTS index is built over the flat copy: same ids, same text, and
    #: `fts.build` reads one directory rather than walking a tree.
    db = fts.build(FLAT, "/tmp/arch.fts")
    bridges = ED["mem10k_bridge"]
    print()

    for title, qkey, rkey in (
            ("PURE VAGUE (no anchor in the question)", "mem10k_q_vague",
             "mem10k_require_vague"),
            ("ANCHORED (one oblique anchor)", "mem10k_q_anchored",
             "mem10k_require_anchored")):
        qs, req = ED[qkey], ED[rkey]
        rows = [
            ("dictionary only (query words)",
             positions(st, db, qs, bridges, req, False, False, False)),
            ("+ bridge",
             positions(st, db, qs, bridges, req, True, False, False)),
            ("+ bridge + FTS filter",
             positions(st, db, qs, bridges, req, True, True, False)),
            ("+ bridge + FTS + class channel k=2",
             positions(st, db, qs, bridges, req, True, True, True, 2)),
            ("+ bridge + FTS + class channel k=4",
             positions(st, db, qs, bridges, req, True, True, True, 4)),
        ]
        report(title, rows, len(qs))


if __name__ == "__main__":
    main()
