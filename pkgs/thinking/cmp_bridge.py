import contextlib, io, json, os, sys
sys.path[:0]=[os.path.join(os.getcwd(),"thinking"), os.getcwd()]
def run(tag, f, w):
    os.environ["RIG_LLM"] = f
    for m in list(sys.modules):
        if m in ("rig","best_cn"): del sys.modules[m]
    import rig, best_cn
    k = dict(best_cn.BEST); k["llm_w"] = w
    if w: k["llm_fill_only"] = 1
    b=io.StringIO()
    with contextlib.redirect_stdout(b):
        d = rig.run(tag, **k)
    r=d["ranks"]; n=len(r)
    cut=lambda t: sum(1 for x in r if 0<x<=t)
    print(f"  {tag:24s} pres {sum(1 for x in r if x>0)}/{n}  "
          f"t1 {cut(1):2d}  t5 {cut(5):2d}  t10 {cut(10):2d}  t20 {cut(20):2d}  "
          f"t50 {cut(50):2d}  pool {d['funcs']}")
    return r
a=run("no bridge", "nope.json", 0.0)
b=run("hand-written bridge", "llm_expansions.hand.json", 1.0)
c=run("stage-0 generated", "llm_expansions.json", 1.0)
print("\n  per-case rank (0 = absent):")
print("   case   none   hand   gen")
for i,(x,y,z) in enumerate(zip(a,b,c)):
    m = "  <-" if z and (not y or z<y) else ("  !!" if y and (not z or z>y) else "")
    print(f"   {i:>4}  {x:>5}  {y:>5}  {z:>5}{m}")
