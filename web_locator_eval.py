"""web_locator_eval -- run the agent's find_bug lane over the planted cases.

Calls exactly what the agent calls -- `thinking.web_locator.locate`, with the
tiers taken from config, not named here -- and scores three things per case
that are usually conflated:

  SHORTLIST   was the true function in the fast model's list, and at what rank?
              This is the part measured at 20/20 (19 at #1) offline.
  LOCATED     did the strong model name the right FILE and land within the
              true function's line span?
  FIXED       does its `replace` restore the line plant_bugs overwrote?

A run can shortlist perfectly and still fail to fix, and that is worth seeing
separately -- the shortlist is this project's contribution, the fix is one
model call on top of it.

`--engine fanout` runs the OLD locator over the same cases through the same
scorer, so the comparison is like for like.

The case's file/line/before/after are read ONLY here, after the answer exists.
Nothing on the locate path ever sees them.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def norm(s):
    return " ".join((s or "").split())


async def one(root, case, style, engine, keep):
    sym = (case.get("symptoms") or {}).get(style) or case.get("symptom") or ""
    from config import DEFAULT_CONFIG as C
    strong = getattr(C, "thinking_model", "") or getattr(C, "router_model", "")
    fast = getattr(C, "router_model", "") or strong
    if engine == "fanout":
        from thinking.bug_locator import locate_bug_fanout
        r = await locate_bug_fanout(root, sym, strong, translate_model=fast)
        return {"shortlist": [], "findings": r.get("findings") or [],
                "functions": len(r.get("candidates") or []),
                "tokens": r.get("tokens") or {}}
    from thinking.web_locator import locate
    return await locate(root, sym, strong, shortlist_model=fast, keep=keep)


def score(case, r):
    tf = (case.get("file") or "").replace(os.sep, "/")
    tl = int(case.get("line") or 0)
    tq = (case.get("qname") or "").split(".")[-1]

    rank = None
    for i, s in enumerate(r.get("shortlist") or [], 1):
        if s["file"] == tf and s["name"] == tq:
            rank = i
            break
    located = False
    for f in (r.get("findings") or [])[:1]:
        if (f.get("file") or "").replace(os.sep, "/") == tf:
            ln = f.get("line")
            located = bool(ln) and abs(int(ln) - tl) <= 40
    # plant_bugs stores `before` = the line it WROTE (buggy) and `after` = the
    # original. A correct fix therefore reproduces `after`.
    fixed = False
    f = (r.get("findings") or [{}])[0]
    if f.get("replace"):
        fixed = norm(case.get("after")) in norm(f["replace"])
    return rank, located, fixed


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("root")
    ap.add_argument("--cases", required=True)
    ap.add_argument("--style", default="vague")
    ap.add_argument("--engine", default="web", choices=("web", "fanout"))
    ap.add_argument("--keep", type=int, default=5)
    ap.add_argument("--out", default="logs/agentbug")
    a = ap.parse_args()

    cases = json.load(open(a.cases, encoding="utf-8"))
    cases = cases.get("cases", cases) if isinstance(cases, dict) else cases

    rows, nrank, nloc, nfix, tin, tout = [], 0, 0, 0, 0, 0
    for c in cases:
        try:
            r = await one(a.root, c, a.style, a.engine, a.keep)
        except Exception as ex:                               # noqa: BLE001
            print(f"  {str(c.get('qname'))[:38]:40s} FAILED: "
                  f"{type(ex).__name__}: {ex}")
            rows.append({"case": c.get("qname"), "error": str(ex)})
            continue
        rank, located, fixed = score(c, r)
        t = r.get("tokens") or {}
        ci = sum(x.get("in", 0) for x in t.values() if isinstance(x, dict))
        co = sum(x.get("out", 0) for x in t.values() if isinstance(x, dict))
        tin += ci
        tout += co
        nrank += bool(rank)
        nloc += located
        nfix += fixed
        rows.append({"case": c.get("qname"), "rank": rank, "located": located,
                     "fixed": fixed, "functions": r.get("functions"),
                     "in": ci, "out": co,
                     "shortlist": r.get("shortlist"),
                     "findings": r.get("findings")})
        print(f"  {str(c.get('qname'))[:38]:40s} "
              f"{r.get('functions', 0):6,} fn  "
              f"rank {(str(rank) if rank else '-'):>3s}  "
              f"{'LOCATED' if located else '       '} "
              f"{'FIXED' if fixed else '     '}  {ci:6,} in / {co:5,} out")

    n = len(cases)
    print(f"\n  ENGINE            {a.engine}")
    print(f"  TRUE FN SHORTLISTED  {nrank}/{n}")
    print(f"  LOCATED (right file, within the function)  {nloc}/{n}")
    print(f"  FIXED (restores the original line)         {nfix}/{n}")
    print(f"  TOKENS  {tin:,} in / {tout:,} out   "
          f"({tin // max(1, n):,} in per case)")
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    json.dump(rows, open(a.out + f".{a.engine}.json", "w", encoding="utf-8"),
              indent=1)
    print(f"  wrote {a.out}.{a.engine}.json")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
