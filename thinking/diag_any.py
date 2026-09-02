"""Where the misses go, on any corpus. Cuts at 20 and 50.

Prints per case: the pool it was ranked in, its rank, how much of the target
function the query actually reached, and how much bigger the winner is. Then
splits the cases at the cut and reports the two groups, which is the only way
to see whether the failures share a cause.

    $env:RIG_ROOT="D:\\ha_core"; $env:RIG_CASES="ha\\cases.json"
    python diag_any.py            # cut 20 by default
    python diag_any.py 50
"""
import contextlib, io, os, statistics, sys, json
import os as _os, sys as _sys
#: `c2e_web` lives in the repo root, one level above this folder; `rig`,
#: `linker` and `web_locator` live beside this file. Import either way round.
_H = _os.path.dirname(_os.path.abspath(__file__))
for _d in (_os.path.join(_H, "thinking"), _H, _os.path.dirname(_H)):
    if _os.path.isdir(_d) and _d not in _sys.path:
        _sys.path.insert(0, _d)

import rig, best_cn
from c2e_web import tok_weight

CUT = int(sys.argv[1]) if len(sys.argv) > 1 else 20


def main():
    import web_locator as WL
    web = WL._web(rig.ROOT)
    b = io.StringIO()
    with contextlib.redirect_stdout(b):
        d = rig.run("cn", **best_cn.BEST)
    ranks, orders, scopes = d["ranks"], d["orders"], d.get("scopes") or [None]*len(rig.CASES)
    pool = d["funcs"]
    print(f"  corpus {rig.ROOT}   {len(rig.CASES)} cases   median pool {pool}")
    print(f"\n  {'rank':>6} {'case':52s} {'reached':>9} {'tgt ln':>7} {'win ln':>7}")
    print("  " + "-" * 92)
    rows = []
    for c, r, only in zip(rig.CASES, ranks, scopes):
        tp = os.path.join(rig.ROOT, *c["file"].split("/"))
        fi = next((j for j, p in enumerate(web.files)
                   if os.path.abspath(p) == os.path.abspath(tp)), None)
        cov = 0.0
        ntok = nl = 0
        if fi is not None:
            fmap = web.func_of(fi)
            toks = {t for f2, li, seq in web.lines if f2 == fi
                    and fmap.get(li, "") == c["qname"] for t in seq if tok_weight(t) > 0}
            ntok = len(toks)
            nl = sum(1 for f2, li, _s in web.lines if f2 == fi
                     and fmap.get(li, "") == c["qname"])
        gated = (fi is not None and only is not None and fi in only)
        rows.append(dict(id=c["id"], rank=r, cov=cov, ntok=ntok, nl=nl,
                         gated=gated, infile=(fi is not None),
                         key=f'{c["file"]}::{c["qname"]}'))
        flag = ""
        if fi is None:
            flag = "  <-- FILE NOT IN WEB"
        elif not gated:
            flag = "  <-- GATED OUT"
        elif r > CUT:
            flag = f"  <-- outside top{CUT}"
        print(f"  {r:>6} {rows[-1]['key'][:52]:52s} {'':>9} {nl:>7} {'':>7}{flag}")
    ok = [x for x in rows if 0 < x["rank"] <= CUT]
    bad = [x for x in rows if x["rank"] > CUT or x["rank"] == 0]
    print(f"\n  {'':6} top{CUT}: {len(ok)}/{len(rows)}"
          f"    top20 {sum(1 for x in rows if 0 < x['rank'] <= 20)}"
          f"    top50 {sum(1 for x in rows if 0 < x['rank'] <= 50)}"
          f"    median {statistics.median([x['rank'] for x in rows]):.0f} of {pool}")
    print(f"\n  IN  top{CUT} (n={len(ok)}): target function has median "
          f"{statistics.median([x['nl'] for x in ok]) if ok else 0:.0f} lines")
    print(f"  OUT        (n={len(bad)}): target function has median "
          f"{statistics.median([x['nl'] for x in bad]) if bad else 0:.0f} lines")
    print(f"    gated out of the pool entirely : "
          f"{sum(1 for x in bad if not x['gated'])} of {len(bad)}")
    print(f"    file not even in the web       : "
          f"{sum(1 for x in bad if not x['infile'])} of {len(bad)}")
    json.dump(rows, open("diag_any.json", "w"), indent=1, default=float)
    print(f"\n  wrote diag_any.json")


if __name__ == "__main__":
    main()
