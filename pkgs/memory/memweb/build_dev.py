"""The dev corpus through the write path -- the half the 10k cannot exercise.

Personal memories touch no files, so the 10k store's folders come from the
class path. These memories touch files, so the folders mirror the project's
own tree, the batches carry `active_files` and a diff, and the diff segment
gets its own dictionary. Same `Store.write` either way.
"""
import json
import sys
import time

import memarch

D = json.load(open("dev/dev_corpus.json"))
OUT = sys.argv[1] if len(sys.argv) > 1 else "storedev"
LINK = "--link" in sys.argv


TREE = json.load(open("dev_topic_tree.json"))


def main():
    st = memarch.Store()
    #: CLASSES for the dev store too. The folder says WHERE in the project a
    #: memory belongs; the class says WHAT it is about. They are orthogonal on
    #: purpose -- a data-loss bug in the parser and one in the store are the
    #: same kind of thing in different places, and a class tree that merely
    #: repeated the folder tree would carry no information at all.
    for path, desc in TREE.items():
        st.topics.ensure(path, desc)
    st.topics.build()

    def labeller(text, tags, existing):
        landed = {t: 1.0 for t in memarch.tokenize(text + " " + tags)
                  if t in st.topics.web.df}
        ranked = [(p, sc) for p, sc in st.topics.rank(landed, keep=3)
                  if p in TREE]
        if not ranked:
            return [memarch.GENERAL]
        best = ranked[0][1]
        keep = [p for p, sc in ranked[:2] if sc >= 0.7 * best]
        return [p for p in keep if "/" in p] or keep

    st.topic_labeller = labeller
    t0 = time.time()
    novs = []
    for r in D["records"]:
        _, nov = st.write(
            r["rid"], r["text"], calls=r["calls"], logs=r["logs"],
            diff=r["diff"], tags=r["tags"], kind=r["kind"],
            active_files=r["files"], prompt_id="p" + r["batch"][1:],
            ts=r["ts"], batch_id=r["batch"],
            #: links written by a BRIDGE-DRIVEN retrieval, not the bare
            #: lexical scorer -- the tags stand in for bridge terms at write
            #: time, being the one thing written from meaning rather than
            #: lifted from the body.
            bridge=r["tags"].split() if LINK else (),
            link_per=1 if LINK else 0)
        novs.append(nov)
    t = time.time() - t0

    if LINK:
        #: TYPED links, from facts the store actually holds, not one blanket
        #: relation. A graph with a single edge type is the blind-adjacency
        #: shape that was measured to make retrieval worse, and it leaves the
        #: type field untested.
        by_file = {}
        for r in D["records"]:
            for f in r["files"]:
                by_file.setdefault(f, []).append(r["rid"])
        for r in D["records"]:
            rec = st.records[r["rid"]]
            #: same write event -> follow-up
            for other in D["records"]:
                if (other["batch"] == r["batch"] and other["rid"] != r["rid"]
                        and not any(l.to == other["rid"] for l in rec.links)):
                    rec.links.append(memarch.Link(other["rid"], "follow-up",
                                                  "explicit", other["tags"]))
            #: same file, different event -> same-artifact, one only
            for f in r["files"]:
                cand = [x for x in by_file[f]
                        if x != r["rid"]
                        and st.records[x].batch != rec.batch
                        and not any(l.to == x for l in rec.links)]
                if cand:
                    o = cand[0]
                    rec.links.append(memarch.Link(
                        o, "same-artifact", "explicit", st.records[o].tags))
                    break
        for later, earlier in D.get("supersedes", {}).items():
            if later in st.records and earlier in st.records:
                st.records[later].links.append(memarch.Link(
                    earlier, "supersedes", "explicit",
                    st.records[earlier].tags))
                st.records[earlier].links.append(memarch.Link(
                    later, "superseded-by", "explicit",
                    st.records[later].tags))
    st.seal()
    wt = st.webs["text"]
    print("WROTE %d dev memories in %.1f s (%.2f ms each)"
          % (len(st.records), t, 1000.0 * t / len(D["records"])))
    print("  folders (mirroring the project) %d: %s"
          % (len(st.by_folder), ", ".join(sorted(st.by_folder))))
    print("  segments  " + ", ".join(
        "%s=%d" % (s, st.webs[s].n_docs) for s in memarch.SEGMENTS
        if s in st.webs))
    print("  postings  text %d, diff %d"
          % (sum(len(v) for v in wt.post.values()),
             sum(len(v) for v in st.webs["diff"].post.values())))
    print("  by_file   %d files, by_symbol %d symbols"
          % (len(st.by_file), len(st.by_symbol)))
    import collections
    tc = collections.Counter(l.type for r in st.records.values()
                             for l in r.links)
    bc = collections.Counter(l.by for r in st.records.values()
                             for l in r.links)
    lk = [len(r.links) for r in st.records.values()]
    print("  batches   %d write events, %.2f memories each"
          % (len(st.batches), len(st.records) / max(1, len(st.batches))))
    print("  linkers   %d batches record the edges they made"
          % sum(1 for b in st.batches.values() if b.linkers))
    print("  links     %d edges, per record min %d med %d max %d"
          % (sum(lk), min(lk), sorted(lk)[len(lk) // 2], max(lk)))
    print("            types %s" % dict(tc))
    print("            written by %s" % dict(bc))
    print("  classes   %d used of %d, %d memories in more than one"
          % (sum(1 for t in st.topics.topics.values() if t.members), len(TREE),
             sum(1 for r in st.records if len(st.topics.of[r]) > 1)))
    print("  novelty   median %.2f" % sorted(novs)[len(novs) // 2])
    print("  address   %s" % str(wt.addr[D["records"][0]["rid"]]))
    st.save(OUT)
    print("saved to %s/" % OUT)


if __name__ == "__main__":
    main()
