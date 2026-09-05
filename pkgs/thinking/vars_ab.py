"""A/B the pass-1 graph with and without variable names."""
import contextlib, io, json, os, sys
sys.path[:0]=[os.path.join(os.getcwd(),"thinking"), os.getcwd()]
import rig, best_cn, cpg, linker, web_locator as WL
HEAD = open("out/hybrid1_prompt.txt", encoding="utf-8").read().split("="*64)[0]
web = WL._web(rig.ROOT)
with contextlib.redirect_stdout(io.StringIO()):
    L = linker.build(rig.ROOT, verbose=False)
    d = rig.run("ab", **best_cn.BEST)
os.makedirs("out/ab", exist_ok=True)
for tag, mv in (("novars", 0), ("vars", 10)):
    b = [HEAD]
    for c, keys in zip(rig.CASES, d["orders"]):
        pool = [(k, n+1) for n, k in enumerate(keys)][:60]
        b.append(f"{'='*64}\nCASE {c['id']}\nREPORT: {rig.SYMP[c['id']]}\n\n"
                 f"{cpg.render(pool, rig.ROOT, web, link=L, max_vars=mv)}\n")
    p = f"out/ab/p1_{tag}.txt"
    open(p, "w", encoding="utf-8").write("\n".join(b))
    print(f"  {p}  {os.path.getsize(p)/3400:,.0f} tokens")
json.dump([{"id": c["id"], "want": f'{c["file"]}::{c["qname"]}'} for c in rig.CASES],
          open("out/ab/key.json", "w"))
