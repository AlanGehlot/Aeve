"""Where does the TARGET FUNCTION sit in a stage's pool, and what beats it?

    python diag.py <stage> [case ...]
"""
import json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
W = os.path.dirname(os.environ.get("AEVE_ENGINE") or os.path.join(os.path.dirname(HERE), "thinking"))
if not os.path.isdir(os.path.join(W, "thinking")):
    W = "/home/claude/work"
sys.path[:0] = [os.path.join(W, "thinking"), W, HERE]
os.chdir(W)
import assemble, score_l2d as S
import web_locator as WL
ROOT = os.environ.get("L2D_REPO", f"{HERE}/repo")
web = WL._web(ROOT)
rel_of = {os.path.relpath(p, ROOT).replace(os.sep, "/"): fi for fi, p in enumerate(web.files)}

stage = sys.argv[1]
only = [int(x) for x in sys.argv[2:]]
ext = assemble.load(stage)
for i in sorted(ext):
    if only and i not in only:
        continue
    f = S.KEY[i]; lines = S.KL[i]["lines"]
    fi = rel_of.get(f)
    fm = web.func_of(fi) if fi is not None else {}
    fns = sorted({fm.get(l - 1, "?") for l in lines})
    order = ext[i]["order"]
    fr = S.file_rank(order, f)
    tr = [n + 1 for n, k in enumerate(order) if k.split("::", 1)[0] == f and k.split("::", 1)[1] in fns]
    print(f"\n== case {i}  {f}:{lines}  fn={fns}  file-rank {fr}  func-rank {tr[:3]}")
    print("   report:", assemble.CASES[i]["symptom"][:110])
    for n, k in enumerate(order[:8]):
        print(f"   {n+1:>3} {k}")
