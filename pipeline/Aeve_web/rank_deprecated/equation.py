"""equation -- compare what the code CONCLUDES, not how it was written.

    python equation.py --root D:/L2D --cases l2d/cases.json --symptoms ...
        --intents l2d/intents.json --terms l2d/terms.json --dirs l2d/dirs_blind.json

WHY NOT STRUCTURE

The model writes the flow its own way. `if x != 0: return a/x else: return 0`
and `return 0 if x == 0 else a/x` are the same computation and different
shapes, so matching shapes punishes the model for phrasing. What cannot differ
is the CONCLUSION: per path, the condition that had to hold and the expression
that came out.

    peek, path 1   GUARD  COMPARE(LtE, ARITH(Add, ATTR(v0,a0), v1),
                                        CALL(f0, ATTR(v0,a1)))
                   RESULT INDEX(ATTR(v0,a1), ARITH(Add, ATTR(v0,a0), v1))

`symbolic` already substitutes -- a name yields what it was assigned -- so
these are algebraic, not textual, and `canonicalise` already renames
isomorphically so two functions with different variable names compare equal.

OPACITY COSTS ALMOST NOTHING HERE, which is the surprise. `len` is unresolved
in 58% of the environment, and it does not matter: it stays `CALL(f0, ...)` on
BOTH sides and cancels. An unknown function is an uninterpreted symbol, not a
hole. That is the difference between this and the runtime approach, where an
unknown call meant an unobservable state.

THE ONE-OPERATOR NEIGHBOURHOOD

The model guesses the INTENDED conclusion. A single-operator bug means the code
concludes something one flip away from it. So for each candidate we score

    d0 = distance(guess, candidate)
    d1 = min over single operator flips f of  distance(guess, flip_f(candidate))

and rank by `d0 - d1`: how much better the candidate would match if ONE
operator were different. A correct function is already as close as it gets and
scores ~0; the buggy one has a flip that closes the gap.

No execution, no oracle, no reproduction. The linker resolves what it can and
everything else stays symbolic.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import statistics
import sys
import warnings
from collections import Counter, defaultdict

warnings.filterwarnings("ignore")
HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.dirname(os.path.dirname(HERE)), os.path.dirname(HERE), HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

FLIP = {"Lt": "LtE", "LtE": "Lt", "Gt": "GtE", "GtE": "Gt",
        "Eq": "NotEq", "NotEq": "Eq", "Is": "IsNot", "IsNot": "Is",
        "In": "NotIn", "NotIn": "In", "And": "Or", "Or": "And"}
_OP = re.compile(r"COMPARE\((\w+)|BOOL\((\w+)")


def equation_of(paths):
    """[(guard, result)] per path -- the conclusion, isomorphic form."""
    out = []
    for p in paths:
        guard, result = [], ""
        for kind, _strict, iso, _shape in p:
            if kind == "BRANCH_TRUE":
                guard.append(iso)
            elif kind == "BRANCH_FALSE":
                guard.append("NOT(" + iso + ")")
            elif kind in ("LOOP_BODY", "LOOP_EMPTY"):
                guard.append("REPEAT(" + iso + ")")
            elif kind in ("RETURN", "YIELD"):
                result = iso
            elif kind == "RAISE":
                result = "RAISE(" + iso + ")"
        out.append((tuple(guard), result))
    return out


def ops_in(eq):
    """Every operator appearing in the guards -- the fault space."""
    c = Counter()
    for guard, _r in eq:
        for g in guard:
            for a, b in _OP.findall(g):
                op = a or b
                #: A CHAINED COMPARISON (`a < b < c`) signs as `COMPARE(LtLt`,
                #: which is one token to the regex and no operator at all. Only
                #: things with a real inverse are part of the fault space.
                if op in FLIP:
                    c[op] += 1
    return c


def flip_eq(eq, op, nth):
    """The same equation with the nth occurrence of `op` flipped."""
    seen = [0]

    def sub(m):
        got = m.group(1) or m.group(2)
        if got != op:
            return m.group(0)
        seen[0] += 1
        if seen[0] - 1 != nth:
            return m.group(0)
        head = "COMPARE(" if m.group(1) else "BOOL("
        f = FLIP.get(op)
        return (head + f) if f else m.group(0)
    return [(tuple(_OP.sub(sub, g) for g in guard), r) for guard, r in eq]


def _toks(s):
    return set(re.findall(r"[A-Za-z_]+", s))


def distance(a, b):
    """1 - overlap between two equations. Guards weigh more than results:
    a single-operator bug lives in a guard."""
    if not a or not b:
        return 1.0
    def parts(eq):
        g, r = Counter(), Counter()
        for guard, res in eq:
            for x in guard:
                g.update(_toks(x))
            r.update(_toks(res))
        return g, r
    ga, ra = parts(a)
    gb, rb = parts(b)

    def cos(x, y):
        if not x or not y:
            return 0.0
        num = sum(x[k] * y[k] for k in set(x) & set(y))
        da = math.sqrt(sum(v * v for v in x.values()))
        db = math.sqrt(sum(v * v for v in y.values()))
        return num / (da * db) if da and db else 0.0
    return 1.0 - (0.7 * cos(ga, gb) + 0.3 * cos(ra, rb))


def guess_equation(intent):
    """The model's flow -> the same kind of object. Its own phrasing is thrown
    away; only what it concludes is kept."""
    out = []
    for path in (intent.get("paths") or ()):
        guard, result = [], ""
        for op in (path.get("ops") or ()):
            k = op.get("kind", "")
            o = op.get("operator") or ""
            args = ",".join(str(a) for a in (op.get("args") or ()))
            if k == "BRANCH_TRUE":
                guard.append(f"COMPARE({o},{args})")
            elif k == "BRANCH_FALSE":
                guard.append(f"NOT(COMPARE({o},{args}))")
            elif k in ("LOOP_BODY", "LOOP_EMPTY"):
                guard.append(f"REPEAT({args})")
            elif k in ("RETURN", "YIELD"):
                result = args
            elif k == "RAISE":
                result = f"RAISE({args})"
            elif k == "AUGASSIGN":
                result = f"ARITH({o},{op.get('target')},{args})"
        out.append((tuple(guard), result))
    return out


def score_candidate(guess_eq, cand_eq):
    """-> (d0, best_d1, which_flip). How much closer would ONE flip get it?"""
    d0 = distance(guess_eq, cand_eq)
    best, which = d0, None
    for op, n in ops_in(cand_eq).items():
        for i in range(min(n, 6)):
            d = distance(guess_eq, flip_eq(cand_eq, op, i))
            if d < best:
                best, which = d, f"{op}->{FLIP[op]}#{i}"
    return d0, best, which


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", required=True)
    ap.add_argument("--cases", required=True)
    ap.add_argument("--symptoms", required=True)
    ap.add_argument("--intents", required=True)
    ap.add_argument("--terms", default="")
    ap.add_argument("--dirs", default="")
    ap.add_argument("--max-paths", type=int, default=8)
    ap.add_argument("--out", default="")
    a = ap.parse_args()

    import features as F
    import symbolic as S
    try:
        import thinking.web_locator as WL
    except Exception:                                          # noqa: BLE001
        import web_locator as WL                               # type: ignore

    cases = json.load(open(a.cases, encoding="utf-8"))
    cases = cases.get("cases", cases) if isinstance(cases, dict) else cases
    syms = [s.get("symptom", "") if isinstance(s, dict) else str(s)
            for s in json.load(open(a.symptoms, encoding="utf-8"))]
    terms = json.load(open(a.terms, encoding="utf-8")) if a.terms else {}
    dirs = json.load(open(a.dirs, encoding="utf-8")) if a.dirs else None
    intents = {}
    for f in json.load(open(a.intents, encoding="utf-8")):
        intents[int(f.get("id", -1))] = f

    def _d(c, f):
        e = (dirs or {}).get(str(c.get("id"))) or {}
        return list(e.get(f) or ()) if isinstance(e, dict) else []

    retrieve = F.default_retriever(
        lambda c: a.root, max_funcs=900, hop=0.5,
        terms_of=(lambda c: terms.get(str(c.get("id")), [])) if terms else None,
        dirs_of=(lambda c: _d(c, "dirs")) if dirs else None,
        prefer_of=(lambda c: _d(c, "prefer")) if dirs else None)

    src_cache, eq_cache = {}, {}

    def eq_for(rel, fname):
        key = f"{rel}::{fname}"
        if key in eq_cache:
            return eq_cache[key]
        if rel not in src_cache:
            p = os.path.join(a.root, rel.replace("/", os.sep))
            try:
                src_cache[rel] = open(p, encoding="utf-8", errors="replace").read()
            except Exception:                                  # noqa: BLE001
                src_cache[rel] = ""
        try:
            paths = S.paths_of_source(src_cache[rel], fname,
                                      max_paths=a.max_paths)
        except Exception:                                      # noqa: BLE001
            paths = []
        eq_cache[key] = equation_of(paths)
        return eq_cache[key]

    R = {k: [] for k in ("phase 1 order", "equation match (d0)",
                         "one-flip gain (d0-d1)", "flip-corrected (d1)")}
    rows = []
    for i, c in enumerate(cases):
        c.setdefault("id", i)
        tgt = f"{(c.get('file') or '').replace(chr(92), '/')}::{c.get('qname')}"
        got = retrieve(c, syms[i], (intents.get(i, {}) or {}).get("possible_names", []))
        pool, p1 = [], {}
        for k, p, n, s in got:
            rel = os.path.relpath(p, a.root).replace(os.sep, "/")
            kk = f"{rel}::{str(n).split('.')[-1]}"
            pool.append(kk)
            p1[kk] = max(p1.get(kk, 0.0), float(s))
        pool = sorted(set(pool))
        hit = tgt in pool
        miss = len(pool) + 1
        g = guess_equation(intents.get(i, {}) or {})
        d0s, d1s, gains, best = {}, {}, {}, None
        for kk in pool:
            rel, fname = kk.split("::", 1)
            ce = eq_for(rel, fname)
            if not ce:
                d0s[kk] = d1s[kk] = 1.0
                gains[kk] = 0.0
                continue
            d0, d1, which = score_candidate(g, ce)
            d0s[kk], d1s[kk] = d0, d1
            gains[kk] = d0 - d1
            if which and (best is None or d0 - d1 > best[0]):
                best = (d0 - d1, kk, which)

        def rank(d, rev):
            o = sorted(pool, key=lambda k: (-d[k]) if rev else d[k])
            return o.index(tgt) + 1 if hit else miss
        R["phase 1 order"].append(
            sorted(pool, key=lambda k: -p1.get(k, 0)).index(tgt) + 1 if hit else miss)
        R["equation match (d0)"].append(rank(d0s, False))
        R["flip-corrected (d1)"].append(rank(d1s, False))
        R["one-flip gain (d0-d1)"].append(rank(gains, True))
        rows.append({"id": i, "target": tgt, "pool": len(pool), "present": hit,
                     "d0": R["equation match (d0)"][-1],
                     "d1": R["flip-corrected (d1)"][-1],
                     "gain": R["one-flip gain (d0-d1)"][-1],
                     "top_flip": best[1:] if best else None,
                     "target_flip": score_candidate(g, eq_for(*tgt.split("::", 1)))[2]
                     if hit else None})
        print(f"  {i:3d} pool {len(pool):4d} {'HIT ' if hit else 'MISS'}"
              f" d0 {rows[-1]['d0']:4d}  d1 {rows[-1]['d1']:4d}"
              f"  gain {rows[-1]['gain']:4d}   {tgt}"
              f"   target's best flip: {rows[-1]['target_flip']}", flush=True)

    print(f"\n{'=' * 74}\n  EQUATIONS, NOT STRUCTURES\n{'=' * 74}")
    print(f"  presence {sum(1 for r in rows if r['present'])}/{len(rows)}")
    print(f"  {'ranker':24s} {'median':>7s} {'top1':>5s} {'top5':>5s} "
          f"{'top10':>6s} {'top20':>6s}")
    for k, v in R.items():
        print(f"  {k:24s} {statistics.median(v):7.0f} "
              f"{sum(1 for x in v if x <= 1):5d} {sum(1 for x in v if x <= 5):5d} "
              f"{sum(1 for x in v if x <= 10):6d} {sum(1 for x in v if x <= 20):6d}")
    if a.out:
        json.dump(rows, open(a.out, "w", encoding="utf-8"), indent=1)
        print(f"\n  wrote {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
