"""Check the stores on disk against what the design says they should be."""
import json, os, sys, collections
import memarch, memweb

def tree(root, limit=14):
    counts = collections.Counter()
    for dp, _, ns in os.walk(root):
        rel = os.path.relpath(dp, root)
        md = [n for n in ns if n.endswith(".md")]
        if md:
            counts[rel] = len(md)
    return counts

def check(store_dir, source_records=None):
    print("=" * 72)
    print("STORE:", store_dir)
    counts = tree(store_dir)
    print("  folders holding memories: %d" % len(counts))
    for f, c in counts.most_common(8):
        print("     %-34s %5d" % (f, c))
    if len(counts) > 8:
        print("     ... %d more" % (len(counts) - 8))
    nb = len(os.listdir(os.path.join(store_dir, "_batches")))
    print("  _batches/ files: %d" % nb)
    print("  _topics.json:    %s" % os.path.exists(os.path.join(store_dir, "_topics.json")))

    st = memarch.Store.load(store_dir)
    n = len(st.records)
    print("  reloaded: %d records, %d batches, %d classes with members"
          % (n, len(st.batches), sum(1 for t in st.topics.topics.values() if t.members)))
    print("  BATCH CARDINALITY: %.2f memories per batch" % (n / max(1, len(st.batches))))

    bad_addr = bad_folder = no_topic = 0
    seg_count = collections.Counter()
    for rid, rec in st.records.items():
        a = st.webs["text"].addr.get(rid)
        if a is None or a.record != rid or a.folder != rec.path:
            bad_addr += 1
        d = os.path.join(store_dir, *rec.path.split("/"), rid + ".md")
        if not os.path.exists(d):
            bad_folder += 1
        if not st.topics.paths_of(rid) and not rec.topics:
            no_topic += 1
        for s in rec.segments:
            if rec.segments[s].strip():
                seg_count[s] += 1
    print("  address mismatches (addr.folder != rec.path): %d" % bad_addr)
    print("  records whose file is NOT at its own path:    %d" % bad_folder)
    print("  records with no class:                        %d" % no_topic)
    print("  segments present: %s" % dict(seg_count))

    # postings resolve
    tok = max(st.webs["text"].post, key=lambda t: len(st.webs["text"].post[t]) if 1 < len(st.webs["text"].post[t]) < 50 else 0)
    res = st.webs["text"].where(tok)
    ok = sum(1 for a, b in res if a and a.record in st.records)
    print("  postings for %-14s resolve to a real address: %d/%d" % (repr(tok), ok, len(res)))

    if source_records:
        src = {r["rid"]: r for r in source_records}
        lost = [rid for rid in src if rid not in st.records]
        seg_lost = sum(1 for rid, r in src.items()
                       if rid in st.records
                       and r.get("diff") and not st.records[rid].segments.get("diff"))
        fold_wrong = 0
        for rid, r in src.items():
            if rid in st.records and r.get("files"):
                want = memarch.folder_of(r["files"])
                if st.records[rid].path != want:
                    fold_wrong += 1
        print("  ROUND TRIP vs source: %d lost, %d diff segments lost, "
              "%d folders != folder_of(active_files)"
              % (len(lost), seg_lost, fold_wrong))
    return st

st10 = check("store10k")
print()
D = json.load(open("dev/dev_corpus.json"))
stdev = check("storedev", D["records"])

print()
print("=" * 72)
print("ONE RECORD FILE, VERBATIM (dev store)")
rid = D["records"][0]["rid"]
rec = stdev.records[rid]
p = os.path.join("storedev", *rec.path.split("/"), rid + ".md")
print("path on disk:", p)
print("-" * 72)
print(open(p).read())
