import contextlib, io, statistics, rig, best_cn
def go(label, **kw):
    b=io.StringIO()
    with contextlib.redirect_stdout(b): d=rig.run(label, **kw)
    r=d["ranks"]
    print(f"  {label:40s} {d['presence']:>3}/20  pool {d['funcs']:>4}  med {statistics.median(r):5.1f}"
          f"   t5 {d['top5']:>2}  t10 {d['top10']:>2}  t20 {d['top20']:>2}  t50 {sum(1 for x in r if x<=50):>2}", flush=True)
    return d
B = dict(best_cn.BEST)
go("as it runs now (expander is a no-op)", **B)
print("  -- 1. the query extender, actually extending ------------------")
for k in (4, 6, 12):
    go(f"   expand_real, k={k}", expand_real=True, expand_k=k, **B)
print("  -- 2. generation switched on (it is a GATE) -------------------")
for g in (0.1, 0.25, 0.4):
    go(f"   min_gen={g}", min_gen=g, **B)
print("  -- both ------------------------------------------------------")
go("   expand_real + min_gen=0.25", expand_real=True, min_gen=0.25, **B)
