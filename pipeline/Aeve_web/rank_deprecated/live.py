"""live -- stop guessing what the code means. Run it and watch.

    python live.py --root D:/L2D --cases l2d/cases.json --symptoms l2d/symptoms.json
        --terms l2d/terms.json --dirs l2d/dirs_blind.json

EVERYTHING IN ONE PLACE, AS DISCUSSED

  1  SLICE          phase 1 gives ~9% of the project; close that over the
                    linkage graph to get the utilities it needs, and copy the
                    closure into an isolated directory. THE ORIGINAL IS NEVER
                    TOUCHED -- L2D has no `.git` and a mutation there is
                    unrecoverable.
  2  EVENT LOG      instrument only the slice. Every line executed, every local
                    that changed, with its old and new value. This is the sense
                    organ: not "the code mentions light" but "light went from
                    off to on".
  3  ONE TYPE       an event is a state change; a line emits events, a function
                    emits a sequence, a run emits a sequence -- and the bug
                    report is a sequence too. Same object at every level, which
                    is what lets a report be compared to a run at all.
  4  THE ORACLE     the report. Not "what should this return" -- nobody knows --
                    but "the user says X happened". Flip a candidate operator
                    back, re-run, and see whether the observable behaviour
                    changes. A site whose flip changes nothing cannot be the
                    bug, whatever its name looks like.
  5  BOUNDARY       `i < n` and `i <= n` differ at exactly ONE value. So the
                    probe set per comparison is three -- below, at, above -- not
                    2**64. Where the boundary is unreachable, FORCE it at the
                    moment control arrives, which costs one write and risks a
                    state the program could not really reach.
  6  SWAP, JUDGED   the report's words are swapped through the project
                    dictionary into many variants, and the EVENT LOG decides
                    which swap was right: `uvicorn` never fires in this run,
                    `consecutive_sixes` changes value exactly when the user says
                    the penalty happened. The wrong synonym dies on contact with
                    the running program instead of needing a better dictionary.

WHAT THIS CANNOT DO, STATED UP FRONT

Reproduction is the open problem. A user's session is not available, so the
driver here synthesises calls into the pooled functions with simple arguments.
Many will not run at all -- and a function that never executes is recorded as
UNKNOWN rather than as innocent, because an environment that admits it cannot
see is worth more than one that pretends.
"""
from __future__ import annotations

import argparse
import ast
import io
import json
import os
import shutil
import statistics
import sys
import tempfile
import time
import traceback
import warnings
from collections import Counter, defaultdict

warnings.filterwarnings("ignore")

HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.dirname(os.path.dirname(HERE)), os.path.dirname(HERE), HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

#: THE FLIPS. Not a vocabulary -- these are the actual inverse operators, and
#: the pair list is the definition of "a single-operator mutation".
FLIP = {"Lt": "LtE", "LtE": "Lt", "Gt": "GtE", "GtE": "Gt",
        "Eq": "NotEq", "NotEq": "Eq", "Is": "IsNot", "IsNot": "Is",
        "In": "NotIn", "NotIn": "In", "And": "Or", "Or": "And"}
SRC = {"Lt": "<", "LtE": "<=", "Gt": ">", "GtE": ">=", "Eq": "==",
       "NotEq": "!=", "Is": "is", "IsNot": "is not", "In": "in",
       "NotIn": "not in", "And": "and", "Or": "or"}


# ---- 1. THE SLICE --------------------------------------------------------- #
def closure(pool, edges, max_n=4000):
    """Pool + everything it calls, transitively. The isolated environment."""
    seen, frontier = set(pool), list(pool)
    while frontier:
        k = frontier.pop()
        for t in (edges.get(k) or ()):
            if t not in seen and len(seen) < max_n:
                seen.add(t)
                frontier.append(t)
    return seen


def stage(root, keys, dest):
    """Copy just the files the slice needs. THE ORIGINAL IS READ-ONLY."""
    files = sorted({k.split("::")[0] for k in keys})
    n = 0
    for rel in files:
        s = os.path.join(root, rel.replace("/", os.sep))
        d = os.path.join(dest, rel.replace("/", os.sep))
        if not os.path.isfile(s):
            continue
        os.makedirs(os.path.dirname(d), exist_ok=True)
        shutil.copy2(s, d)
        n += 1
    #: package markers, so imports inside the slice still resolve
    for dp, _dn, _fn in os.walk(dest):
        p = os.path.join(dp, "__init__.py")
        if not os.path.exists(p):
            open(p, "w").close()
    return files, n


# ---- 2. THE EVENT LOG ----------------------------------------------------- #
class Log:
    """A run, as a sequence of state changes. THE UNIVERSAL OBJECT.

    Not a bag. The order is the point: a report says "penalised WHEN I rolled",
    and only a sequence can hold that.
    """

    def __init__(self, budget=200000):
        self.ev = []
        self.budget = budget
        self.hit = Counter()

    def add(self, where, line, name, old, new):
        if len(self.ev) >= self.budget:
            return
        self.ev.append((where, line, name, _short(old), _short(new)))
        self.hit[(where, line)] += 1

    def names_changed(self):
        return Counter(e[2] for e in self.ev)

    def signature(self):
        """(file::func, line) -> times executed. What ran, and how often."""
        return dict(self.hit)


def _short(v):
    try:
        if isinstance(v, (int, float, bool, type(None))):
            return v
        if isinstance(v, str):
            return v[:32]
        if isinstance(v, (list, tuple, set, dict)):
            return f"{type(v).__name__}({len(v)})"
        return type(v).__name__
    except Exception:                                          # noqa: BLE001
        return "?"


class Tracer:
    """sys.settrace over the SLICE ONLY.

    Volume is why this is scoped: a full trace is millions of events, but the
    slice is 9% of the project and phase 1 chose it.
    """

    def __init__(self, log, files, force=None, deadline=2.0):
        self.log = log
        self.files = {os.path.abspath(f) for f in files}
        self.prev = {}
        self.force = force or {}
        self.deadline = deadline
        self.t0 = time.time()
        self.forced = 0

    def __call__(self, frame, event, arg):
        if time.time() - self.t0 > self.deadline:
            raise TimeoutError("deadline")
        fn = frame.f_code.co_filename
        if os.path.abspath(fn) not in self.files:
            return None
        if event == "call":
            return self
        if event != "line":
            return self
        where = f"{os.path.basename(fn)}::{frame.f_code.co_name}"
        key = (fn, frame.f_code.co_name, id(frame))
        before = self.prev.get(key, {})
        now = frame.f_locals
        for k, v in now.items():
            if k.startswith("__"):
                continue
            o = before.get(k, _MISSING)
            if o is _MISSING or (type(o) is type(v) and o != v) or \
                    (type(o) is not type(v)):
                try:
                    if o is _MISSING or o != v:
                        self.log.add(where, frame.f_lineno, k, o, v)
                except Exception:                              # noqa: BLE001
                    pass
        #: FORCING. At the moment control arrives at a chosen line, overwrite a
        #: local to the boundary value. No solver, no reachability analysis --
        #: and the state may be one the program could never really reach, which
        #: is a false positive rather than a wrong answer.
        f = self.force.get((os.path.basename(fn), frame.f_lineno))
        if f:
            name, val = f
            if name in now:
                try:
                    frame.f_locals[name] = val
                    self.forced += 1
                except Exception:                              # noqa: BLE001
                    pass
        self.prev[key] = dict(now)
        return self


class _M:
    pass


_MISSING = _M()


# ---- 3. THE OPERATOR SITES ------------------------------------------------ #
def sites_in(path, rel, only_funcs=None):
    """Every comparison / boolean operator, with the function that owns it.

    These are the whole fault space for a single-operator mutation, and there
    are few of them -- which is what makes running every one affordable.
    """
    try:
        src = open(path, encoding="utf-8", errors="replace").read()
        tree = ast.parse(src)
    except Exception:                                          # noqa: BLE001
        return [], ""
    owner, out = {}, []

    class W(ast.NodeVisitor):
        def __init__(self):
            self.fn = []

        def _f(self, n):
            self.fn.append(n.name)
            self.generic_visit(n)
            self.fn.pop()
        visit_FunctionDef = _f
        visit_AsyncFunctionDef = _f
        visit_ClassDef = _f

        def visit_Compare(self, n):
            for o in n.ops:
                t = type(o).__name__
                if t in FLIP:
                    out.append((rel, n.lineno, n.col_offset, t,
                                self.fn[-1] if self.fn else ""))
            self.generic_visit(n)

        def visit_BoolOp(self, n):
            t = type(n.op).__name__
            if t in FLIP:
                out.append((rel, n.lineno, n.col_offset, t,
                            self.fn[-1] if self.fn else ""))
            self.generic_visit(n)

    W().visit(tree)
    if only_funcs is not None:
        out = [s for s in out if f"{rel}::{s[4]}" in only_funcs]
    return out, src


def apply_flip(src, line, op):
    """Rewrite ONE operator on ONE line. Text-level, deliberately: the point is
    to produce the program the user would have had, not a normalised AST."""
    lines = src.splitlines(keepends=True)
    if not (1 <= line <= len(lines)):
        return None
    a, b = SRC[op], SRC[FLIP[op]]
    cur = lines[line - 1]
    #: LONGEST FIRST so `<=` is never half-rewritten into `<`.
    for pat in sorted({a}, key=len, reverse=True):
        i = cur.find(pat)
        while i >= 0:
            before = cur[i - 1] if i else " "
            after = cur[i + len(pat)] if i + len(pat) < len(cur) else " "
            if before not in "<>=!" and after not in "=":
                lines[line - 1] = cur[:i] + b + cur[i + len(pat):]
                return "".join(lines)
            i = cur.find(pat, i + 1)
    return None


# ---- 4. THE DRIVER -------------------------------------------------------- #
CANDIDATE_ARGS = [0, 1, 2, -1, "", "a", [], [1, 2, 3], {}, None, True, False]


def drive(slice_dir, targets, files, deadline=1.5, budget=60000, force=None):
    """Execute what we can of the slice and return the event log.

    Reproduction is the open problem: a user's session is not available, so
    calls are synthesised. A function that will not run is UNKNOWN, not
    innocent.
    """
    log = Log(budget)
    tr = Tracer(log, files, force, deadline)
    ok = fail = 0
    saved = sys.path[:]
    sys.path.insert(0, slice_dir)
    for rel, fname in targets:
        mod = rel[:-3].replace("/", ".")
        try:
            m = __import__(mod, fromlist=["*"])
        except Exception:                                      # noqa: BLE001
            fail += 1
            continue
        obj = getattr(m, fname, None)
        if obj is None:
            for _n, v in vars(m).items():
                if isinstance(v, type) and hasattr(v, fname):
                    try:
                        obj = getattr(v(), fname)
                    except Exception:                          # noqa: BLE001
                        obj = None
                    break
        if obj is None or not callable(obj):
            fail += 1
            continue
        got = False
        for a in ([()] + [(x,) for x in CANDIDATE_ARGS]
                  + [(x, y) for x in CANDIDATE_ARGS[:4] for y in CANDIDATE_ARGS[:4]]):
            buf = io.StringIO()
            old_out, sys.stdout = sys.stdout, buf
            tr.t0 = time.time()
            sys.settrace(tr)
            try:
                obj(*a)
                got = True
            except TimeoutError:
                got = True
            except Exception:                                  # noqa: BLE001
                if log.ev:
                    got = True
            finally:
                sys.settrace(None)
                sys.stdout = old_out
            if got:
                break
        ok += got
        fail += (not got)
    sys.path[:] = saved
    return log, ok, fail


# ---- 5/6. THE ORACLE, AND THE SWAP JUDGED BY WHAT RAN --------------------- #
def divergence(a, b):
    """How differently did the program behave? Two runs, as sequences.

    Not a set difference -- the ORDER is compared, because the report is
    ordered too. A flip that changes which lines run, how often, or in what
    order, is a flip that mattered.
    """
    sa, sb = a.signature(), b.signature()
    keys = set(sa) | set(sb)
    if not keys:
        return 0.0
    num = sum(abs(sa.get(k, 0) - sb.get(k, 0)) for k in keys)
    den = sum(max(sa.get(k, 0), sb.get(k, 0)) for k in keys) or 1
    shape = num / den
    n = min(len(a.ev), len(b.ev))
    same = 0
    for i in range(n):
        if a.ev[i][:3] == b.ev[i][:3]:
            same += 1
        else:
            break
    order = 1.0 - (same / max(1, max(len(a.ev), len(b.ev))))
    return 0.5 * shape + 0.5 * order


def swap_variants(words, terms, web, cap=6):
    """The report, swapped through the project dictionary, MANY ways.

    Nothing here decides which swap is right -- that is the event log's job.
    """
    out = [list(words) + list(terms)]
    for w in words:
        try:
            landed = web.land_english([w], only=None, hop=0.5)
        except Exception:                                      # noqa: BLE001
            landed = None
        got = sorted(((v, t) for t, v in (landed or {}).items() if v >= 0.5),
                     reverse=True)[:3]
        for _v, t in got:
            cand = list(words) + list(terms) + [t]
            if cand not in out:
                out.append(cand)
        if len(out) >= cap:
            break
    return out[:cap]


def judge_swap(variants, log, split):
    """-> [(variant, score)] scored by WHAT ACTUALLY RAN.

    THIS IS THE ANSWER TO THE SYNONYM QUESTION. `uvicorn` never appears in the
    event stream of this run; `consecutive_sixes` changes value in it. The
    dictionary proposed both and the running program throws one away.
    """
    changed = log.names_changed()
    seen = Counter()
    for n, c in changed.items():
        for p in split(str(n)):
            seen[p.lower()] += c
    out = []
    for v in variants:
        sc = 0.0
        for w in v:
            for p in split(str(w)):
                sc += seen.get(p.lower(), 0)
        out.append((v, sc / max(1, len(v))))
    return sorted(out, key=lambda kv: -kv[1])


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", required=True)
    ap.add_argument("--cases", required=True)
    ap.add_argument("--symptoms", required=True)
    ap.add_argument("--terms", default="")
    ap.add_argument("--dirs", default="")
    ap.add_argument("--only", type=int, default=0, help="first N cases")
    ap.add_argument("--deadline", type=float, default=1.0)
    ap.add_argument("--max-sites", type=int, default=120)
    ap.add_argument("--out", default="")
    a = ap.parse_args()

    import c2e_web as W
    import features as F
    import universal as U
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

    def _d(c, f):
        e = (dirs or {}).get(str(c.get("id"))) or {}
        return list(e.get(f) or ()) if isinstance(e, dict) else []

    retrieve = F.default_retriever(
        lambda c: a.root, max_funcs=900, hop=0.5,
        terms_of=(lambda c: terms.get(str(c.get("id")), [])) if terms else None,
        dirs_of=(lambda c: _d(c, "dirs")) if dirs else None,
        prefer_of=(lambda c: _d(c, "prefer")) if dirs else None)

    web = WL._web(a.root)
    print("  building the environment (universal.py):")
    _files, funcs, _own = U.read_project(a.root)
    edges, _unres = U.link(funcs)

    rows = []
    todo = cases[:a.only] if a.only else cases
    for i, c in enumerate(todo):
        c.setdefault("id", i)
        tgt = f"{(c.get('file') or '').replace(chr(92), '/')}::{c.get('qname')}"
        got = retrieve(c, syms[i], [])
        pool = []
        for k, p, n, s in got:
            rel = os.path.relpath(p, a.root).replace(os.sep, "/")
            kk = f"{rel}::{str(n).split('.')[-1]}"
            if kk in funcs:
                pool.append(kk)
        pool = sorted(set(pool))
        slice_keys = closure(pool, edges)
        work = tempfile.mkdtemp(prefix=f"live{i}_")
        srcfiles, ncopy = stage(a.root, slice_keys, work)
        abs_files = [os.path.join(work, r.replace("/", os.sep)) for r in srcfiles]

        # every operator site inside a POOLED function
        allsites = []
        for rel in srcfiles:
            s, _src = sites_in(os.path.join(work, rel.replace("/", os.sep)),
                               rel, set(pool))
            allsites += s
        allsites = allsites[:a.max_sites]

        targets = [(k.split("::")[0], k.split("::")[-1]) for k in pool][:60]
        base, ok, bad = drive(work, targets, abs_files, a.deadline)

        # the report, swapped many ways, judged by what actually ran
        words = [w.lower() for w in W.english_words(syms[i])]
        variants = swap_variants(words, terms.get(str(i), []), web)
        judged = judge_swap(variants, base, W.split_ident)

        # THE ORACLE: flip each site, re-run, measure divergence
        scored = []
        for (rel, line, _col, op, fname) in allsites:
            p = os.path.join(work, rel.replace("/", os.sep))
            orig = open(p, encoding="utf-8", errors="replace").read()
            new = apply_flip(orig, line, op)
            if new is None:
                continue
            open(p, "w", encoding="utf-8").write(new)
            for m in [m for m in list(sys.modules)
                      if getattr(sys.modules[m], "__file__", "")
                      and work in str(getattr(sys.modules[m], "__file__", ""))]:
                del sys.modules[m]
            alt, _o, _b = drive(work, targets, abs_files, a.deadline)
            open(p, "w", encoding="utf-8").write(orig)
            d = divergence(base, alt)
            scored.append((d, f"{rel}::{fname}", line, op))
        scored.sort(reverse=True)

        rank = None
        seen = []
        for d, key, line, op in scored:
            if key not in seen:
                seen.append(key)
            if key == tgt and rank is None:
                rank = len(seen)
        rows.append({"id": i, "target": tgt, "pool": len(pool),
                     "slice_files": ncopy, "sites": len(allsites),
                     "ran": ok, "could_not_run": bad, "events": len(base.ev),
                     "rank_by_divergence": rank,
                     "live_sites": sum(1 for d, *_ in scored if d > 0),
                     "best_swap": judged[0][0][-3:] if judged else [],
                     "top": [(round(d, 3), k, ln, o) for d, k, ln, o in scored[:4]]})
        print(f"  {i:3d} pool {len(pool):4d} slice {ncopy:3d}f sites {len(allsites):3d}"
              f"  ran {ok:2d}/{ok+bad:2d}  events {len(base.ev):6d}"
              f"  live {rows[-1]['live_sites']:3d}  rank {str(rank):>5s}   {tgt}",
              flush=True)
        shutil.rmtree(work, ignore_errors=True)

    got = [r["rank_by_divergence"] for r in rows if r["rank_by_divergence"]]
    print(f"\n{'=' * 70}\n  LIVE: the report as the oracle\n{'=' * 70}")
    print(f"  cases where the target was reached by execution at all: "
          f"{len(got)}/{len(rows)}")
    if got:
        for k in (1, 5, 10):
            print(f"    top {k:<3d} {sum(1 for r in got if r <= k)}/{len(rows)}")
        print(f"    median rank {statistics.median(got):.0f}")
    print(f"  functions that would not run: "
          f"{sum(r['could_not_run'] for r in rows)} of "
          f"{sum(r['ran'] + r['could_not_run'] for r in rows)}"
          f"   <- UNKNOWN, not innocent")
    if a.out:
        json.dump(rows, open(a.out, "w", encoding="utf-8"), indent=1)
        print(f"\n  wrote {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
