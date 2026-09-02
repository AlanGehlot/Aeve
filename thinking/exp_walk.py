import contextlib, io, statistics, rig, best_cn
def go(label, **kw):
    b=io.StringIO()
    with contextlib.redirect_stdout(b): d=rig.run(label, **kw)
    r=d["ranks"]
    print(f"  {label:44s} {d['presence']:>3}/20 med {statistics.median(r):5.1f}"
          f"  t5 {d['top5']:>2} t10 {d['top10']:>2} t20 {d['top20']:>2} t50 {sum(1 for x in r if x<=50):>2}", flush=True)
    return d
B=dict(best_cn.BEST)
go("baseline", **B)
go("meaning only (mean_w=2)", mean_w=2.0, **B)
print("  -- next-n walk: what the corpus would say next -----------------")
for w in (1.0, 2.0, 4.0):
    go(f"   walk pred, w={w}, n=10", walk_w=w, walk_mode="pred", walk_n=10, **B)
print("  -- next-n walk: what actually follows --------------------------")
for n in (2, 5):
    go(f"   walk next, w=2.0, n={n}", walk_w=2.0, walk_mode="next", walk_n=n, **B)
print("  -- both ---------------------------------------------------------")
go("   meaning 2.0 + walk next 2.0 n=2", mean_w=2.0, walk_w=2.0, walk_mode="next", walk_n=2, **B)
