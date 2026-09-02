import contextlib, io, json, statistics, sys
import os as _os, sys as _sys
#: `c2e_web` lives in the repo root, one level above this folder; `rig`,
#: `linker` and `web_locator` live beside this file. Import either way round.
_H = _os.path.dirname(_os.path.abspath(__file__))
for _d in (_os.path.join(_H, "thinking"), _H, _os.path.dirname(_H)):
    if _os.path.isdir(_d) and _d not in _sys.path:
        _sys.path.insert(0, _d)

import rig, best_cn
def go(label, **kw):
    b = io.StringIO()
    with contextlib.redirect_stdout(b):
        d = rig.run(label, **kw)
    r = d["ranks"]
    print(f"  {label:34s} {d['presence']:>3}/{len(r)}  pool {d['funcs']:>4}  "
          f"median {statistics.median(r):6.1f}  = top {statistics.median(r)/max(1,d['funcs'])*100:5.2f}%"
          f"   t1 {d['top1']:>2}  t5 {d['top5']:>2}  t10 {d['top10']:>2}  t20 {d['top20']:>2}", flush=True)
    return d
if __name__ == "__main__":
    B = dict(best_cn.BEST)
    print(f"  corpus {rig.ROOT}   {len(rig.CASES)} cases\n")
    a = go("no bridge beyond morphology", **{**B, "cn_w": 0.0})
    b = go("+ ConceptNet (w=0.9)", **B)
    c = go("ConceptNet as the bridge too", bridge_src="conceptnet", **B)
    json.dump({"nocn": a["ranks"], "cn": b["ranks"], "cn_bridge": c["ranks"]},
              open("cn_result.json", "w"), indent=1)
