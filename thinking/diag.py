"""THE 6. Two numbers per case: how much of the target function the query
actually reached, and how much bigger the winner is."""
import io, contextlib, os, json, statistics, audit, rig
from c2e_web import tok_weight

NB = dict(drop_w=(0.25, 0.3, 0.1), odd_reduce="rate", odd_k=3.0)
rows = []
for c in rig.CASES:
    b = io.StringIO()
    with contextlib.redirect_stdout(b):
        r = audit.ledger(c["id"], **NB)
    web = audit.CAP["web"]; landed = r["landed"]
    tp = os.path.join(rig.ROOT, *c["file"].split("/"))
    fi = next((j for j, p in enumerate(web.files)
               if os.path.abspath(p) == os.path.abspath(tp)), None)
    reach = tot = 0.0; nlanded = ntok = 0
    if fi is not None:
        fmap = web.func_of(fi)
        toks = set(t for f2, li, seq in web.lines if f2 == fi
                   and fmap.get(li, "") == c["qname"] for t in seq if tok_weight(t) > 0)
        ntok = len(toks); nlanded = sum(1 for t in toks if t in landed)
    per = r["per"]; want = r["want"]
    tn = per[want]["n"] if want in per else 0
    ts = per[want]["sc"] if want in per else 0.0
    win = r["order"][0]
    rows.append(dict(cid=c["id"], name=want, at=r["at"], ntok=ntok, nlanded=nlanded,
                     cov=nlanded / ntok if ntok else 0.0, tn=tn, ts=ts,
                     wn=per[win]["n"], ws=per[win]["sc"], win=win))

print(f"  {'rank':>5} {'case':34s} {'query reached':>14} {'tgt lines':>10} {'winner lines':>13} {'x bigger':>9}")
print("  " + "-" * 92)
for r in sorted(rows, key=lambda r: r["at"] or 999):
    flag = "   <-- NOT IN TOP 20" if (r["at"] == 0 or r["at"] > 20) else ""
    print(f"  {r['at'] or '-':>5} {r['name']:34s} "
          f"{r['nlanded']:>4}/{r['ntok']:<3} {r['cov']*100:>5.0f}%  "
          f"{r['tn']:>10} {r['wn']:>13} {r['wn']/max(1,r['tn']):>8.0f}x{flag}")

ok = [r for r in rows if r["at"] and r["at"] <= 20]
bad = [r for r in rows if not r["at"] or r["at"] > 20]
print(f"\n  IN TOP 20  (n={len(ok)}) : query reached {statistics.mean([r['cov'] for r in ok])*100:5.1f}% "
      f"of the target's tokens | target has {statistics.median([r['tn'] for r in ok]):.0f} lines, "
      f"winner {statistics.median([r['wn'] for r in ok]):.0f}")
print(f"  OUTSIDE    (n={len(bad)}) : query reached {statistics.mean([r['cov'] for r in bad])*100:5.1f}% "
      f"| target has {statistics.median([r['tn'] for r in bad]):.0f} lines, "
      f"winner {statistics.median([r['wn'] for r in bad]):.0f}")
json.dump(rows, open("diag.json", "w"), indent=1, default=float)
