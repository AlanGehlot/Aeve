"""The dev store in the pool metric. Arms added one at a time."""
import json
import sys
from collections import defaultdict

import memarch

D = json.load(open("dev/dev_corpus.json"))
BR = json.load(open("dev_bridge.json"))
STORE = sys.argv[1] if len(sys.argv) > 1 else "storedev"


def positions(st, kw, follow):
    out = defaultdict(list)
    allp = []
    keep = len(st.records)
    for i, q in enumerate(D["queries"]):
        rows = st.retrieve(q["q"], bridge_terms=BR[str(i)], keep=keep,
                           active_files=q["active_files"], follow=follow,
                           topic_channel=False, **kw)
        ids = [r for r, _ in rows]
        p = ids.index(q["gold"]) + 1 if q["gold"] in ids else None
        out[q["shape"]].append(p)
        allp.append(p)
    return allp, out


def line(label, pos, n):
    got = [p for p in pos if p]
    worst = str(max(got)) if len(got) == n else "-"
    med = sorted(got)[len(got) // 2] if got else "-"
    return "%-32s %9s %14s %7s %8s" % (
        label, "%d/%d" % (len(got), n), worst,
        "%d/%d" % (sum(1 for p in got if p == 1), n), med)


ARMS = [
    ("dictionary only (query words)", dict(only={"query"}, attr_w=0.0,
                                           folder_channel=False), 0),
    ("+ bridge", dict(only={"query", "bridge"}, attr_w=0.0,
                      folder_channel=False), 0),
    ("+ links (bridge-written)", dict(only={"query", "bridge"}, attr_w=0.0,
                                      folder_channel=False), None),
    ("+ diff channel", dict(only={"query", "bridge", "diff"}, attr_w=0.0,
                            folder_channel=False), None),
    ("+ attributes (files/folder)", dict(only={"query", "bridge", "diff"},
                                         attr_w=0.5, folder_channel=False), None),
    ("+ folder channel", dict(only={"query", "bridge", "diff"}, attr_w=0.5,
                              folder_channel=True), None),
]


def main():
    st = memarch.Store.load(STORE)
    n = len(D["queries"])
    print("store %s: %d memories, %d folders, %d symbols indexed"
          % (STORE, len(st.records), len(st.by_folder), len(st.by_symbol)))
    print()
    print("=== ALL QUERIES  n=%d" % n)
    print()
    print("%-32s %9s %14s %7s %8s"
          % ("configuration", "presence", "pool for 100%", "rank@1", "median"))
    shapes = {}
    for label, kw, follow in ARMS:
        allp, byshape = positions(st, kw, follow)
        print(line(label, allp, n))
        shapes[label] = byshape
    print()
    for shape in ("prose", "symbol", "located"):
        print("=== %s  n=10" % shape.upper())
        print()
        print("%-32s %9s %14s %7s %8s"
              % ("configuration", "presence", "pool for 100%", "rank@1",
                 "median"))
        for label, _, _ in ARMS:
            print(line(label, shapes[label][shape], 10))
        print()


if __name__ == "__main__":
    main()
