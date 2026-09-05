"""The new mechanisms, on a corpus that has files, folders and diffs.

Arms are cumulative from the left, so each line is "what the previous line had,
plus one thing". Reported per query SHAPE as well as overall, because the
shapes exist to separate what each mechanism can possibly help with:

  prose    no symbol, no file named. The CONTROL -- diff and attributes have
           nothing to bite on, so a movement here would mean something is
           leaking rather than working.
  symbol   the question names a function. The diff channel's case.
  located  the user is working in a folder. The attribute/folder case.

n = 10 per shape. The noise floor is 1. Nothing here separates arms that
differ by one.
"""
import json
import sys
from collections import defaultdict

import memarch

D = json.load(open("dev/dev_corpus.json"))
BRIDGE = json.load(open("dev_bridge.json"))
KEEPS = (1, 5, 10, 30)


def build_store(link_supersedes=True):
    st = memarch.Store()
    for r in D["records"]:
        b = memarch.Batch("b" + r["rid"][1:], prompt_id="p" + r["rid"][1:],
                          active_files=r["files"], diff=r["diff"], ts=r["ts"])
        st.add_batch(b)
        st.add(memarch.Record(
            r["rid"],
            {"text": r["text"], "calls": r["calls"], "logs": r["logs"],
             "diff": r["diff"]},
            batch=b.id, kind=r["kind"], tags=r["tags"]))
    st.build()

    derived = 0
    correct = 0
    if link_supersedes:
        #: DERIVED, NOT ASSUMED. The proposal is checked against the ground
        #: truth the generator holds (an earlier batch that really did touch
        #: the same symbol) so the derivation's own precision is a number,
        #: not an assumption.
        truth = D.get("supersedes", {})
        for rid, rec in list(st.records.items()):
            for other, n in st.derive_supersedes(rec)[:1]:
                derived += 1
                #: checked against the PLANTED edge, not against the same
                #: condition the derivation used -- otherwise the precision
                #: is circular and means nothing.
                if truth.get(rid) == other:
                    correct += 1
                rec.links.append(memarch.Link(other, "supersedes", "diff"))
                st.records[other].links.append(
                    memarch.Link(rid, "superseded-by", "diff"))
        st.build()
    return st, derived, correct


ARMS = [
    ("query only",        dict(only={"query"},                        attr_w=0.0, folder_channel=False)),
    ("+ bridge",          dict(only={"query", "bridge"},              attr_w=0.0, folder_channel=False)),
    ("+ diff channel",    dict(only={"query", "bridge", "diff"},      attr_w=0.0, folder_channel=False)),
    ("+ attr boost",      dict(only={"query", "bridge", "diff"},      attr_w=0.5, folder_channel=False)),
    ("+ folder channel",  dict(only={"query", "bridge", "diff"},      attr_w=0.5, folder_channel=True)),
    ("+ calls channel",   dict(only=None,                             attr_w=0.5, folder_channel=True)),
]


def evaluate(st, arm_kw, follow):
    hits = {k: 0 for k in KEEPS}
    by_shape = defaultdict(lambda: {k: 0 for k in KEEPS})
    worst = 0
    for i, q in enumerate(D["queries"]):
        rows = st.retrieve(q["q"], bridge_terms=BRIDGE[str(i)],
                           active_files=q["active_files"], keep=60,
                           follow=follow, **arm_kw)
        ids = [r for r, _ in rows]
        pos = ids.index(q["gold"]) + 1 if q["gold"] in ids else None
        worst = max(worst, pos or 10 ** 6)
        for k in KEEPS:
            if pos and pos <= k:
                hits[k] += 1
                by_shape[q["shape"]][k] += 1
    return hits, by_shape, worst


def main():
    #: the MAIN table is run WITHOUT the diff-derived supersedes edges.
    #: They are measured below and they do not work; wiring a mechanism into
    #: the table that its own measurement rejects is how a number stops
    #: describing the system.
    st, _, _ = build_store(False)
    stx, derived, correct = build_store(True)
    n = len(D["queries"])
    print("corpus %d records, %d queries, %d folders"
          % (len(st.records), n, len(st.by_folder)))
    print("segments indexed: " + ", ".join(
        "%s=%d" % (s, st.webs[s].n_docs) for s in memarch.SEGMENTS))
    planted = len(D.get("supersedes", {}))
    print("supersedes: planted %d, derived %d, of the derived %d are the "
          "planted edge  (recall %d/%d)"
          % (planted, derived, correct, correct, planted))
    print()

    head = "%-18s " % "" + "".join("%7s" % ("@%d" % k) for k in KEEPS) + "   worst"
    print(head)
    print("-" * len(head))
    for label, kw in ARMS:
        hits, by_shape, worst = evaluate(st, kw, follow=None)
        print("%-18s " % label
              + "".join("%7s" % ("%d/%d" % (hits[k], n)) for k in KEEPS)
              + "%8s" % (worst if worst < 10 ** 6 else "miss"))
    print()

    print("by query shape, @10  (n=10 each, noise floor 1)")
    print("%-18s %8s %8s %8s" % ("", "prose", "symbol", "located"))
    for label, kw in ARMS:
        _, by_shape, _ = evaluate(st, kw, follow=None)
        print("%-18s %8s %8s %8s" % (
            label,
            "%d/10" % by_shape["prose"][10],
            "%d/10" % by_shape["symbol"][10],
            "%d/10" % by_shape["located"][10]))
    print()

    hits_a, _, _ = evaluate(stx, ARMS[-1][1], follow=None)
    hits_b, _, _ = evaluate(st, ARMS[-1][1], follow=0)
    print("diff-derived supersedes, as a link channel (all channels on)")
    print("  following them : " +
          " ".join("@%d %d" % (k, hits_a[k]) for k in KEEPS))
    print("  no links       : " +
          " ".join("@%d %d" % (k, hits_b[k]) for k in KEEPS))


if __name__ == "__main__":
    main()
