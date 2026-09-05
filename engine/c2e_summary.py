"""
c2e_summary — put every ablation's recall table side by side.

A single recall table tells you how the system did. It does not tell you what
any STAGE cost, and that is the only question worth asking of a funnel: the
file gate, the function gate, its cap and the symptom text are each a knob
someone chose, and none of them was ever priced.

    python c2e_summary.py logs\\eval-A.json logs\\eval-B.json ...
"""
from __future__ import annotations

import json
import os
import sys

KS = (1, 5, 10, 25, 50, 100)


def load(p):
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception as e:
        print(f"  (skipping {p}: {type(e).__name__})")
        return None


def recall(rows, col, k):
    return sum(1 for r in rows if r.get(col) and r[col] <= k)


def main(paths):
    runs = [(os.path.splitext(os.path.basename(p))[0].replace("eval-", ""),
             load(p)) for p in paths]
    runs = [(n, r) for n, r in runs if r]
    if not runs:
        print("no usable result files")
        return 1

    for col in ("lexical", "vector", "fused"):
        print(f"\n{col.upper():<22}" + "".join(f"{('@'+str(k)):>7}" for k in KS)
              + "     cases")
        for name, rows in runs:
            line = f"  {name:<20}"
            for k in KS:
                line += f"{100*recall(rows,col,k)/max(1,len(rows)):>6.0f}%"
            line += f"{len(rows):>10}"
            print(line)

    print("\nWHERE CASES WERE LOST")
    for name, rows in runs:
        lost = {}
        for r in rows:
            if not r.get("in_corpus"):
                lost[r.get("lost_at") or "?"] = lost.get(r.get("lost_at") or "?", 0) + 1
        tot = sum(lost.values())
        detail = ", ".join(f"{n} {k}" for k, n in sorted(lost.items(),
                                                         key=lambda kv: -kv[1]))
        print(f"  {name:<20} {tot:>3} of {len(rows):<3} never reached the ranker"
              + (f"   ({detail})" if detail else ""))

    print("\nMEDIAN RANK (fused, cases that reached the ranker)")
    for name, rows in runs:
        got = sorted(r["fused"] for r in rows if r.get("fused"))
        med = got[len(got)//2] if got else None
        print(f"  {name:<20} {str(med):>6}   ({len(got)} of {len(rows)} ranked)")

    # Per-case diff against the first run, so a change that helps on average
    # but wrecks three cases is visible instead of averaged away.
    if len(runs) > 1:
        base_name, base = runs[0]
        bykey = {r["case"]: r for r in base}
        for name, rows in runs[1:]:
            shared = [r for r in rows if r["case"] in bykey]
            if not shared:
                continue
            better = [r for r in shared
                      if (r.get("fused") or 10**9) < (bykey[r["case"]].get("fused") or 10**9)]
            worse = [r for r in shared
                     if (r.get("fused") or 10**9) > (bykey[r["case"]].get("fused") or 10**9)]
            print(f"\n{name} vs {base_name}: {len(better)} better, "
                  f"{len(worse)} worse, {len(shared)-len(better)-len(worse)} same")
            for r in sorted(worse, key=lambda r: -(r.get("fused") or 10**9))[:5]:
                b = bykey[r["case"]].get("fused")
                print(f"    worse  {r['case'][:44]:<46} {b} -> {r.get('fused')}")
            for r in sorted(better, key=lambda r: (r.get("fused") or 10**9))[:5]:
                b = bykey[r["case"]].get("fused")
                print(f"    better {r['case'][:44]:<46} {b} -> {r.get('fused')}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(sys.argv[1:]))
