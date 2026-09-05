"""THE WHOLE ARCHITECTURE AT ONCE on the 10,000 memories, as stored.

No ablation. Every mechanism the store has is on: the dictionary with its
postings and addresses, the bridge channel, the class channel, the link
channel, the attribute boost, the folder channel and the all-but-one FTS
filter. One configuration, both question sets.
"""
import json
import sys
import time

import fts
import memarch

ED = json.load(open("eval_data.json"))
STORE = sys.argv[1] if len(sys.argv) > 1 else "store10k"
FLAT = sys.argv[2] if len(sys.argv) > 2 else "mem10k"
KS = (1, 5, 10, 50)


def main():
    st = memarch.Store.load(STORE)
    db = fts.build(FLAT, "/tmp/full.fts")
    wt = st.webs["text"]
    n_rec = len(st.records)
    print("store: %d memories | %d folders | %d classes | %d postings | "
          "%d addresses | %d batches"
          % (n_rec, len(st.by_folder),
             sum(1 for t in st.topics.topics.values() if t.members),
             sum(len(v) for v in wt.post.values()), len(wt.addr),
             len(wt.batches)))
    print("links written in this corpus: %d  (personal memories, none written "
          "at build time -- the link channel is inert here)"
          % sum(1 for r in st.records.values() if r.links))
    print()

    for title, qkey, rkey in (
            ("PURE VAGUE (no anchor in the question)", "mem10k_q_vague",
             "mem10k_require_vague"),
            ("ANCHORED (one oblique anchor)", "mem10k_q_anchored",
             "mem10k_require_anchored")):
        qs, req = ED[qkey], ED[rkey]
        pos, t0 = [], time.time()
        for q, gold in qs:
            rows = st.retrieve(
                q,
                bridge_terms=ED["mem10k_bridge"].get(gold, []),
                require=req.get(gold) or [],
                fts_db=db,
                keep=n_rec,
                #: EVERYTHING ON.
                only=None,
                topic_channel=True, topic_keep=2,
                folder_channel=True,
                attr_w=0.5,
                follow=None,
            )
            ids = [r for r, _ in rows]
            pos.append(ids.index(gold) + 1 if gold in ids else None)
        dt = (time.time() - t0) / len(qs)

        got = [p for p in pos if p]
        n = len(qs)
        print("=== %s  n=%d" % (title, n))
        for k in KS:
            print("   top-%-3d      %d/%d" % (k, sum(1 for p in got if p <= k), n))
        print("   presence     %d/%d" % (len(got), n))
        print("   POOL for 100%% presence   %s"
              % (max(got) if len(got) == n else "-- not reached"))
        print("   median rank  %d" % sorted(got)[len(got) // 2])
        print("   %.0f ms per query, pool is %.2f%% of the corpus"
              % (1000 * dt, 100.0 * max(got) / n_rec))
        print()


if __name__ == "__main__":
    main()
