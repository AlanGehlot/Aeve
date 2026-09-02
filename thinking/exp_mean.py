import contextlib, io, statistics, rig, best_cn
def go(label, **kw):
    b=io.StringIO()
    with contextlib.redirect_stdout(b): d=rig.run(label, **kw)
    r=d["ranks"]
    print(f"  {label:40s} {d['presence']:>3}/20 med {statistics.median(r):5.1f}"
          f"  t5 {d['top5']:>2} t10 {d['top10']:>2} t20 {d['top20']:>2} t50 {sum(1 for x in r if x<=50):>2}", flush=True)
    return d
B=dict(best_cn.BEST)
go("baseline (no meaning)", **B)
for w in (0.5, 1.0, 2.0, 4.0, 8.0):
    go(f"   distributional meaning, w={w}", mean_w=w, **B)
