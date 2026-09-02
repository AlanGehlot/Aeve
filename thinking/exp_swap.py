import contextlib, io, statistics, rig, best_cn
def go(label, **kw):
    b=io.StringIO()
    with contextlib.redirect_stdout(b): d=rig.run(label, **kw)
    r=d["ranks"]
    print(f"  {label:38s} {d['presence']:>3}/20 pool {d['funcs']:>4} med {statistics.median(r):5.1f}"
          f"  t5 {d['top5']:>2} t10 {d['top10']:>2} t20 {d['top20']:>2} t50 {sum(1 for x in r if x<=50):>2}", flush=True)
    return d
B=dict(best_cn.BEST)
go("baseline (no swap, no meaning)", **B)
print("  -- 1+2. swap the query, run several readings ------------------")
for n in (2, 4, 6):
    go(f"   nquery={n}", nquery=n, **B)
print("  -- 3. whole-line meaning vs whole query -----------------------")
for w in (0.5, 1.0, 2.0):
    go(f"   mean_w={w} (vector)", mean_w=w, **B)
go("   mean_w=1.0 (scalar, as specified)", mean_w=1.0, mean_mode="scalar", **B)
print("  -- all three -------------------------------------------------")
go("   nquery=4 + mean_w=1.0", nquery=4, mean_w=1.0, **B)
