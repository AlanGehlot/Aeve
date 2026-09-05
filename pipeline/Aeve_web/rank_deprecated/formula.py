"""formula -- substitute the same variables, evaluate to a FORMULA, compare.

Not a number. `f(2)=5` and `g(2)=5` proves nothing -- many formulas agree at a
point. What must be equal is the expression you are left holding.

    code   COMPARE(LtE, ARITH(Add, ATTR(v0,a0), v1), CALL(f0, ATTR(v0,a1)))
    model  COMPARE(NotEq, v1, CONST)

Both sides already use the SAME variable convention -- `flow_schema` names the
model's slots v0/f0/a0 precisely "so the guess and the real code produce
identical signatures", and `symbolic.canonicalise` renames the code the same
way. So the alignment problem I was worried about is already solved by
construction, and the two formulas can be compared directly.

CANONICAL FORM, so phrasing does not count against the model:

  * commutative operators (Add, Mult, Eq, NotEq, And, Or, BitAnd, BitOr) get
    their operands sorted, so `a+b` and `b+a` are one formula.
  * comparisons are flipped to a single direction, so `a < b` and `b > a` are
    one formula.
  * `NOT(COMPARE(op,...))` folds to `COMPARE(inverse(op),...)`.

MATCH LEVELS -- the "family" idea, made precise:

  EXACT     the formulas are identical after normalising
  FAMILY    identical except for leaf constants -- the same computation on
            different literals
  ONE-OP    identical except ONE operator. THIS IS THE BUG SIGNATURE: the
            model wrote what was intended, the code does the same thing with
            one operator changed.
  SHAPE     the same tree shape, more than one operator apart
  none      different computations
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
import warnings
from collections import Counter

warnings.filterwarnings("ignore")
HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.dirname(os.path.dirname(HERE)), os.path.dirname(HERE), HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

COMMUTATIVE = {"Add", "Mult", "Eq", "NotEq", "And", "Or", "BitAnd", "BitOr"}
INVERSE = {"Lt": "GtE", "GtE": "Lt", "Gt": "LtE", "LtE": "Gt",
           "Eq": "NotEq", "NotEq": "Eq", "Is": "IsNot", "IsNot": "Is",
           "In": "NotIn", "NotIn": "In"}
MIRROR = {"Lt": "Gt", "Gt": "Lt", "LtE": "GtE", "GtE": "LtE"}
OPS = set(INVERSE) | {"Add", "Sub", "Mult", "Div", "FloorDiv", "Mod", "Pow",
                      "And", "Or", "Not", "USub", "BitAnd", "BitOr"}


def parse(sig):
    """`HEAD(a,b,c)` -> ('HEAD', [children]). Leaves stay strings."""
    sig = (sig or "").strip()
    i = sig.find("(")
    if i < 0 or not sig.endswith(")"):
        return sig
    head, body, args, depth, cur = sig[:i], sig[i + 1:-1], [], 0, []
    for ch in body:
        if ch == "," and depth == 0:
            args.append("".join(cur).strip())
            cur = []
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        cur.append(ch)
    if cur:
        args.append("".join(cur).strip())
    return (head, [parse(x) for x in args])


def norm(t, negate=False):
    """Canonical form. Phrasing is removed; the computation is kept."""
    if not isinstance(t, tuple):
        s = str(t)
        #: every literal is one leaf, so FAMILY can see past the constant
        return "C" if s.startswith("C<") or s.isdigit() else s
    head, kids = t
    if head == "NOT" and len(kids) == 1:
        return norm(kids[0], not negate)
    if head in ("COMPARE", "BOOL", "ARITH", "UNARY") and kids:
        op = kids[0] if not isinstance(kids[0], tuple) else None
        rest = [norm(k) for k in kids[1:]]
        if op is None:
            return (head, [norm(k) for k in kids])
        if negate and op in INVERSE:
            op = INVERSE[op]
        #: ONE DIRECTION ONLY, so `a < b` and `b > a` are the same formula
        #: repr() so a subtree and a leaf are comparable -- the ordering only
        #: has to be TOTAL and stable, not meaningful.
        if op in MIRROR and len(rest) == 2 and repr(rest[0]) > repr(rest[1]):
            op, rest = MIRROR[op], [rest[1], rest[0]]
        if op in COMMUTATIVE:
            rest = sorted(rest, key=repr)
        return (head, [op] + rest)
    out = (head, [norm(k) for k in kids])
    return ("NOT", [out]) if negate else out


def shape(t):
    """The tree with every operator blanked -- structure alone."""
    if not isinstance(t, tuple):
        return "_"
    head, kids = t
    return (head, [("*" if (not isinstance(k, tuple) and k in OPS) else shape(k))
                   for k in kids])


def ops_of(t, out=None):
    out = [] if out is None else out
    if isinstance(t, tuple):
        for k in t[1]:
            if not isinstance(k, tuple) and k in OPS:
                out.append(k)
            else:
                ops_of(k, out)
    return out


def compare(a, b):
    """-> ('EXACT'|'FAMILY'|'ONE-OP'|'SHAPE'|None, detail)."""
    if a == b:
        return "EXACT", None
    sa, sb = shape(a), shape(b)
    if sa != sb:
        return None, None
    oa, ob = ops_of(a), ops_of(b)
    if oa == ob:
        #: same shape, same operators -> only the leaves differ
        return "FAMILY", None
    diff = [(x, y) for x, y in zip(oa, ob) if x != y]
    if len(diff) == 1:
        return "ONE-OP", f"{diff[0][1]}->{diff[0][0]}"
    return "SHAPE", None


RANK = {"EXACT": 4, "ONE-OP": 3, "FAMILY": 2, "SHAPE": 1, None: 0}


def formulas_of_paths(paths):
    """[(guards, result)] as normalised FORMULAS, per path."""
    out = []
    for p in paths:
        g, r = [], None
        for kind, _strict, iso, _shape in p:
            if kind == "BRANCH_TRUE":
                g.append(norm(parse(iso)))
            elif kind == "BRANCH_FALSE":
                g.append(norm(parse(iso), negate=True))
            elif kind in ("LOOP_BODY", "LOOP_EMPTY"):
                g.append(norm(parse(iso)))
            elif kind in ("RETURN", "YIELD", "RAISE"):
                r = norm(parse(iso))
        if g or r is not None:
            out.append((tuple(g), r))
    return out


def formulas_of_guess(intent):
    """The model's flow, through the SAME normaliser."""
    out = []
    for path in (intent.get("paths") or ()):
        g, r = [], None
        for op in (path.get("ops") or ()):
            k, o = op.get("kind", ""), op.get("operator") or ""
            args = [str(x) for x in (op.get("args") or ())]
            if k in ("BRANCH_TRUE", "BRANCH_FALSE", "MATCH_CASE"):
                sig = f"COMPARE({o},{','.join(args)})" if o else \
                      (args[0] if args else "v0")
                g.append(norm(parse(sig), negate=(k == "BRANCH_FALSE")))
            elif k in ("LOOP_BODY", "LOOP_EMPTY"):
                g.append(norm(parse(args[0] if args else "v0")))
            elif k in ("RETURN", "YIELD"):
                r = norm(parse(args[0] if args else "v0"))
            elif k == "RAISE":
                r = norm(parse(args[0] if args else "v0"))
            elif k == "AUGASSIGN":
                r = norm(parse(f"ARITH({o},{op.get('target','v0')},"
                               f"{args[-1] if args else 'C'})"))
        if g or r is not None:
            out.append((tuple(g), r))
    return out


def match(guess, cand):
    """Best match level per guess path, summed. The model wrote N paths; how
    many of them does this candidate actually compute?"""
    if not guess or not cand:
        return 0.0, Counter(), []
    tally, notes = Counter(), []
    total = 0.0
    for gg, gr in guess:
        best, bnote = 0, None
        for cg, cr in cand:
            sc = 0
            #: guards and result are scored the same way -- both are formulas
            for x in gg:
                lv = max((RANK[compare(x, y)[0]] for y in cg), default=0)
                sc += lv
            if gr is not None and cr is not None:
                lv, note = compare(gr, cr)
                sc += RANK[lv] * 2
                if lv in ("ONE-OP", "EXACT"):
                    bnote = note or lv
            for x in gg:
                for y in cg:
                    lv, note = compare(x, y)
                    if lv == "ONE-OP" and not bnote:
                        bnote = note
            if sc > best:
                best, best_note = sc, bnote
        total += best
        tally[best] += 1
        if best and 'best_note' in dir() and best_note:
            notes.append(best_note)
    n = max(1, len(guess))
    return total / n, tally, notes


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", required=True)
    ap.add_argument("--cases", required=True)
    ap.add_argument("--symptoms", required=True)
    ap.add_argument("--intents", required=True)
    ap.add_argument("--terms", default="")
    ap.add_argument("--dirs", default="")
    ap.add_argument("--max-paths", type=int, default=8)
    ap.add_argument("--show", type=int, default=2)
    ap.add_argument("--out", default="")
    a = ap.parse_args()

    import features as F
    import symbolic as S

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

    src, fcache = {}, {}

    def formulas(rel, fn):
        k = f"{rel}::{fn}"
        if k in fcache:
            return fcache[k]
        if rel not in src:
            p = os.path.join(a.root, rel.replace("/", os.sep))
            try:
                src[rel] = open(p, encoding="utf-8", errors="replace").read()
            except Exception:                                  # noqa: BLE001
                src[rel] = ""
        try:
            paths = S.paths_of_source(src[rel], fn, max_paths=a.max_paths)
        except Exception:                                      # noqa: BLE001
            paths = []
        fcache[k] = formulas_of_paths(paths)
        return fcache[k]

    R = {"phase 1 order": [], "formula match": [], "formula + phase 1": []}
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
        g = formulas_of_guess(intents.get(i, {}) or {})
        sc, notes = {}, {}
        for kk in pool:
            rel, fn = kk.split("::", 1)
            v, _t, nt = match(g, formulas(rel, fn))
            sc[kk] = v
            notes[kk] = nt[:2]
        mx = max(sc.values()) if sc else 1.0
        mp = max(p1.values()) if p1 else 1.0
        blend = {k: sc[k] / (mx or 1) + p1.get(k, 0) / (mp or 1) for k in pool}

        def rk(d):
            o = sorted(pool, key=lambda k: -d.get(k, -1))
            return o.index(tgt) + 1 if hit else miss
        R["phase 1 order"].append(rk(p1))
        R["formula match"].append(rk(sc))
        R["formula + phase 1"].append(rk(blend))
        top = sorted(pool, key=lambda k: -sc[k])[:3]
        rows.append({"id": i, "target": tgt, "pool": len(pool), "present": hit,
                     "formula": R["formula match"][-1],
                     "blend": R["formula + phase 1"][-1],
                     "target_score": round(sc.get(tgt, 0), 2),
                     "target_notes": notes.get(tgt, []),
                     "top": [(t, round(sc[t], 2), notes[t]) for t in top]})
        print(f"  {i:3d} pool {len(pool):4d} {'HIT ' if hit else 'MISS'}"
              f"  formula {rows[-1]['formula']:4d}  blend {rows[-1]['blend']:4d}"
              f"   {tgt}   score {rows[-1]['target_score']}"
              f" {rows[-1]['target_notes']}", flush=True)

    print(f"\n{'=' * 74}\n  SAME VARIABLES IN, FORMULA OUT\n{'=' * 74}")
    print(f"  presence {sum(1 for r in rows if r['present'])}/{len(rows)}")
    print(f"  {'ranker':22s} {'median':>7s} {'top1':>5s} {'top5':>5s} "
          f"{'top10':>6s} {'top20':>6s}")
    for k, v in R.items():
        print(f"  {k:22s} {statistics.median(v):7.0f} "
              f"{sum(1 for x in v if x <= 1):5d} {sum(1 for x in v if x <= 5):5d} "
              f"{sum(1 for x in v if x <= 10):6d} {sum(1 for x in v if x <= 20):6d}")
    if a.out:
        json.dump(rows, open(a.out, "w", encoding="utf-8"), indent=1)
        print(f"\n  wrote {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
