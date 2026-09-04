"""Why the winner beat the target, for one case, under the stage-c knobs.

    python ledger.py <case> [nshow]
"""
import contextlib, io, json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
W = os.path.dirname(os.environ.get("AEVE_ENGINE") or os.path.join(os.path.dirname(HERE), "thinking"))
if not os.path.isdir(os.path.join(W, "thinking")):
    W = "/home/claude/work"
sys.path[:0] = [os.path.join(W, "thinking"), W, HERE]
os.chdir(W)
i = int(sys.argv[1]); nshow = int(sys.argv[2]) if len(sys.argv) > 2 else 5
cd = f"{HERE}/work/{i:03d}"
os.environ.update(RIG_ROOT=f"{HERE}/repo", RIG_CASES=f"{cd}/cases.json",
                  RIG_DIRS=f"{cd}/dirs.json", RIG_LLM=f"{cd}/llm.json",
                  PYTHONHASHSEED="0")
import rig, best_cn, c2e_web, score_l2d as S
import web_locator as WL
ROOT = os.environ["RIG_ROOT"]
knobs = dict(best_cn.BEST, llm_w=1.0, llm_fill_only=1, expand_real=1, expand_k=6, expand_syn=0)
for k, v in json.loads(os.environ.get("LEDGER_KNOBS", "{}")).items():
    knobs[k] = v
with contextlib.redirect_stdout(io.StringIO()):
    d = rig.run("ledger", **knobs)
web = rig.STATE["_web"]; landed = rig.STATE["_landed"]; rows = rig.STATE["_rows"]
order = d["orders"][0]
f = S.KEY[i]; lines = S.KL[i]["lines"]
rel_of = {os.path.relpath(p, ROOT).replace(os.sep, "/"): fi for fi, p in enumerate(web.files)}
fi_t = rel_of[f]; fm = web.func_of(fi_t)
tfn = sorted({fm.get(l - 1, "?") for l in lines})
print(f"case {i}: {f}:{lines} in {tfn}")
print("report:", rig.SYMP[0])
print("words :", rig.STATE["_words"])
top = sorted(landed.items(), key=lambda kv: -kv[1])
print("landed (top 40 of %d):" % len(landed), ", ".join(f"{t}:{w:.2f}" for t, w in top[:40]))
by = {}
for sc, w, odd, why, fi, li, nh in rows:
    fn = web.func_of(fi).get(li, "")
    if not fn:
        continue
    rel = os.path.relpath(web.files[fi], ROOT).replace(os.sep, "/")
    by.setdefault(f"{rel}::{fn}", []).append((sc, w, odd, why, li, nh))
def show(k):
    r = order.index(k) + 1 if k in order else 0
    v = by.get(k, [])
    print(f"\n-- {k}  rank {r}  lines {len(v)}  sum {sum(x[0] for x in v):.2f}")
    for sc, w, odd, why, li, nh in sorted(v, key=lambda x: -x[0])[:8]:
        txt = web._read(fi_of[k], li, 1) if k in fi_of else ""
        print(f"   {li+1:>4} sc {sc:6.2f} = w {w:5.2f} + odd {odd:5.2f}  hits {nh}  | {txt.strip()[:70]}")
        for h in (why or [])[:2]:
            print(f"         odd@{h[0]} {h[1]!r} p={h[2]:.2f} usual={h[3]!r}")
fi_of = {k: rel_of[k.split('::')[0]] for k in by if k.split('::')[0] in rel_of}
for k in order[:nshow]:
    show(k)
for fn in tfn:
    show(f"{f}::{fn}")
