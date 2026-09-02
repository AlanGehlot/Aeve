"""universal -- the project as an ENVIRONMENT, described by what each substance
does, how, and why.

    python universal.py --root D:/L2D --show ludo/dice.py::roll
    python universal.py --root D:/L2D --cases l2d/cases.json --symptoms ... --match

THE DESIGN, AS SPECIFIED

  * NO INVENTED VOCABULARY. Converting words to numbers only gives characters,
    and inventing an alphabet of effect-labels is the same mistake one level
    up. Nothing here is named by me: the operations are the grammar's own node
    kinds, the values are the program's own, and a call's meaning is the
    analysed body of the thing being called.

  * WHAT a substance does   -- guessed from its name, the names it binds, and
                               its owner. The ONLY guess in the system, and it
                               is carried separately from everything else so
                               it can never contaminate the exact parts.
  * HOW it does it          -- the graph: which values are read, written, and
                               which operations are applied.
  * WHY it happens          -- the GUARD CHAIN. A store nested inside two
                               conditions does not simply happen; it happens
                               *when* those conditions hold. That is the why,
                               and it is why this is a branching flow graph and
                               not a list.

  * ONE TYPE AT EVERY LEVEL. A line, a block, a function and a file are all an
    `Effect`, composed the same way. So a report pitched at file level compares
    against a file and one pitched at a line compares against a line, with the
    same machinery, and "the caller matched instead of the callee" stops being
    an error and becomes navigation.

  * A CALL IS NOT A SYMBOL. It is a link to where the thing is defined, and the
    meaning is that body's Effect. Unresolvable calls stay UNKNOWN and are
    counted, because a partly-perceived environment that admits it is worth
    more than a complete fiction.

  * RESOLUTION IS A FIXPOINT, not a descent. `_parse_expression` calls
    `_parse_term` calls `_parse_factor` calls `_parse_expression`; descending
    never terminates. Every substance starts UNKNOWN, every round recomputes
    using the previous round's answers, and it stops when a whole round changes
    nothing. Effects only ever grow, which is what makes it settle.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import statistics
import sys
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.dirname(os.path.dirname(HERE)), os.path.dirname(HERE), HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)


class Effect:
    """THE ONE TYPE. A line has one, a block has one, a function has one, a
    file has one, and they compose by the same rule.

    `guard` is what had to be true for this to happen at all -- the why.
    `kids` are the effects nested inside it, so the branching structure is kept
    rather than flattened into a bag, which is the thing every earlier attempt
    threw away at the first step.
    """
    __slots__ = ("kind", "name", "reads", "writes", "ops", "consts", "calls",
                 "guard", "kids", "line", "unknown")

    def __init__(self, kind, name="", line=0, guard=()):
        self.kind = kind          # line | block | func | file
        self.name = name
        self.line = line
        self.guard = tuple(guard)  # the conditions above it, outermost first
        self.reads = Counter()
        self.writes = Counter()
        self.ops = Counter()      # grammar node kinds -- Add, Lt, Subscript...
        self.consts = Counter()
        self.calls = Counter()    # name -> times, before resolution
        self.kids = []
        self.unknown = 0

    def absorb(self, o, scale=1):
        for a, b in ((self.reads, o.reads), (self.writes, o.writes),
                     (self.ops, o.ops), (self.consts, o.consts),
                     (self.calls, o.calls)):
            for k, n in b.items():
                a[k] += n * scale
        self.unknown += o.unknown

    def rolled(self):
        """This effect plus everything nested inside it."""
        out = Effect(self.kind, self.name, self.line, self.guard)
        out.absorb(self)
        for k in self.kids:
            out.absorb(k.rolled())
        return out

    def depth(self):
        return 1 + max([k.depth() for k in self.kids] or [0])

    def size(self):
        return 1 + sum(k.size() for k in self.kids)


class Reader(ast.NodeVisitor):
    """One file -> a file Effect containing function Effects containing blocks.

    THE OPERATIONS ARE NOT MINE. `Add`, `Lt`, `Subscript`, `Compare` are the
    grammar's node kinds; nothing is translated into a vocabulary I chose.
    """

    def __init__(self, rel):
        self.rel = rel
        self.file = Effect("file", rel)
        self.stack = [self.file]
        self.guard = []
        self.cls = []
        self.owner = {}
        self.funcs = {}

    # -- helpers ---------------------------------------------------------- #
    def cur(self):
        return self.stack[-1]

    def _expr(self, node, eff):
        """The maths of one expression, recorded as it is written."""
        for n in ast.walk(node):
            t = type(n).__name__
            if isinstance(n, ast.Name):
                if isinstance(n.ctx, ast.Store):
                    eff.writes[n.id] += 1
                else:
                    eff.reads[n.id] += 1
            elif isinstance(n, ast.Attribute):
                (eff.writes if isinstance(n.ctx, ast.Store) else eff.reads)[n.attr] += 1
                eff.ops["Attribute"] += 1
            elif isinstance(n, ast.Subscript):
                eff.ops["Subscript"] += 1
            elif isinstance(n, ast.Call):
                f = n.func
                if isinstance(f, ast.Name):
                    eff.calls[f.id] += 1
                elif isinstance(f, ast.Attribute):
                    eff.calls[f.attr] += 1
                eff.ops["Call"] += 1
            elif isinstance(n, ast.Constant):
                eff.consts[repr(n.value)[:24]] += 1
            elif isinstance(n, (ast.BinOp, ast.UnaryOp, ast.BoolOp)):
                eff.ops[type(n.op).__name__] += 1
            elif isinstance(n, ast.Compare):
                for o in n.ops:
                    eff.ops[type(o).__name__] += 1
            elif isinstance(n, ast.Await):
                #: PROVENANCE, NOT NESTING. The value does not come from the
                #: enclosing function; it comes from whatever is awaited, and
                #: the link records that rather than the indentation.
                eff.ops["Await"] += 1

    def _line(self, node, kindname):
        e = Effect("line", kindname, getattr(node, "lineno", 0), self.guard)
        self._expr(node, e)
        self.cur().kids.append(e)
        return e

    # -- structure --------------------------------------------------------- #
    def visit_ClassDef(self, n):
        self.cls.append(n.name)
        e = Effect("func", f"{self.rel}::{n.name}", n.lineno, self.guard)
        self.funcs[e.name] = e
        self.stack.append(e)
        self.file.kids.append(e)
        for b in n.bases:
            self._expr(b, e)
        self.generic_visit(n)
        self.stack.pop()
        self.cls.pop()

    def _fn(self, n):
        key = f"{self.rel}::{n.name}"
        e = Effect("func", key, n.lineno, self.guard)
        self.owner[key] = self.cls[-1] if self.cls else ""
        for a in list(n.args.args) + list(n.args.kwonlyargs):
            e.writes[a.arg] += 1
        self.funcs[key] = e
        self.cur().kids.append(e)
        self.stack.append(e)
        self.generic_visit(n)
        self.stack.pop()
    visit_FunctionDef = _fn
    visit_AsyncFunctionDef = _fn

    def _branch(self, n, label, test):
        b = Effect("block", label, n.lineno, self.guard)
        if test is not None:
            self._expr(test, b)
        self.cur().kids.append(b)
        self.stack.append(b)
        #: THE GUARD CHAIN IS THE WHY. Everything below runs only when this
        #: condition held, and the chain is carried down so a line five levels
        #: in knows all five reasons it happened.
        self.guard = self.guard + [f"{label}@{n.lineno}"]
        for st in n.body:
            self.visit(st)
        self.guard = self.guard[:-1]
        self.stack.pop()
        orelse = getattr(n, "orelse", None)
        if orelse:
            o = Effect("block", label + ".else", n.lineno, self.guard)
            self.cur().kids.append(o)
            self.stack.append(o)
            self.guard = self.guard + [f"{label}.else@{n.lineno}"]
            for st in orelse:
                self.visit(st)
            self.guard = self.guard[:-1]
            self.stack.pop()

    def visit_If(self, n):
        self._branch(n, "If", n.test)

    def visit_While(self, n):
        self._branch(n, "While", n.test)

    def visit_For(self, n):
        b = Effect("block", "For", n.lineno, self.guard)
        self._expr(n.target, b)
        self._expr(n.iter, b)
        self.cur().kids.append(b)
        self.stack.append(b)
        self.guard = self.guard + [f"For@{n.lineno}"]
        for st in n.body:
            self.visit(st)
        self.guard = self.guard[:-1]
        self.stack.pop()
    visit_AsyncFor = visit_For

    def visit_Try(self, n):
        self._branch(n, "Try", None)
        for h in n.handlers:
            self._branch(h, "Except", None)

    def visit_With(self, n):
        self._branch(n, "With", None)
    visit_AsyncWith = visit_With

    # -- statements -------------------------------------------------------- #
    def visit_Assign(self, n):
        self._line(n, "Assign")

    def visit_AugAssign(self, n):
        self._line(n, "AugAssign")

    def visit_Return(self, n):
        self._line(n, "Return")

    def visit_Expr(self, n):
        self._line(n, "Expr")

    def visit_Raise(self, n):
        self._line(n, "Raise")

    def visit_Assert(self, n):
        self._line(n, "Assert")


# --------------------------------------------------------------------------- #
def read_project(root, verbose=True):
    """The environment: every file, every function, as Effects."""
    files, funcs, owner = {}, {}, {}
    bad = 0
    for dp, _dn, fn in os.walk(root):
        for f in fn:
            if not f.endswith(".py"):
                continue
            p = os.path.join(dp, f)
            rel = os.path.relpath(p, root).replace(os.sep, "/")
            try:
                tree = ast.parse(open(p, encoding="utf-8", errors="replace").read())
            except Exception:                                  # noqa: BLE001
                bad += 1
                continue
            r = Reader(rel)
            r.visit(tree)
            files[rel] = r.file
            funcs.update(r.funcs)
            owner.update(r.owner)
    if verbose:
        print(f"  environment: {len(files):,} files, {len(funcs):,} substances"
              f" ({bad} unreadable)")
    return files, funcs, owner


def link(funcs, verbose=True):
    """A call name -> the substances that define it. THE LINKAGE."""
    by_name = defaultdict(list)
    for k in funcs:
        by_name[k.split("::")[-1]].append(k)
    edges, unresolved = {}, Counter()
    for k, e in funcs.items():
        tgt = Counter()
        for name, n in e.rolled().calls.items():
            hit = by_name.get(name)
            if hit and len(hit) <= 4:
                for h in hit:
                    if h != k:
                        tgt[h] += n
            else:
                unresolved[name] += n
        edges[k] = tgt
    if verbose:
        tot = sum(unresolved.values())
        cov = sum(sum(v.values()) for v in edges.values())
        print(f"  linkage: {cov:,} calls resolved, {tot:,} unresolved "
              f"({100*tot/max(1,tot+cov):.0f}% of the environment is opaque)")
        print(f"  the opaque head: "
              f"{', '.join(f'{n}x{c}' for n, c in unresolved.most_common(10))}")
    return edges, unresolved


def settle(funcs, edges, decay=0.5, max_rounds=12, verbose=True):
    """THE FIXPOINT. Every substance starts knowing only itself; each round it
    absorbs what it calls, using the PREVIOUS round's answers. Stops when a
    whole round adds nothing.

    Descent cannot work here -- `_parse_expression` calls `_parse_term` calls
    `_parse_factor` calls `_parse_expression`, and `parse` is called by 77
    things. Iterating settles those together instead of waiting on them.
    """
    cur = {k: e.rolled() for k, e in funcs.items()}
    for rnd in range(max_rounds):
        nxt, changed = {}, 0
        for k, base in cur.items():
            e = Effect("func", k, funcs[k].line)
            e.absorb(base)
            for t, n in (edges.get(k) or {}).items():
                src = cur.get(t)
                if src is not None:
                    e.absorb(src, scale=decay)
            before = len(base.reads) + len(base.writes) + len(base.ops)
            after = len(e.reads) + len(e.writes) + len(e.ops)
            if after != before:
                changed += 1
            nxt[k] = e
        cur = nxt
        if verbose:
            print(f"    round {rnd + 1}: {changed:,} substances still growing",
                  flush=True)
        if not changed:
            break
    return cur


def describe(e, funcs, owner, root=None, n=8):
    """WHAT / HOW / WHY for one substance, in its own terms."""
    r = e.rolled() if e.kids else e
    out = []
    nm = e.name.split("::")[-1]
    own = owner.get(e.name, "")
    out.append(f"  {e.name}")
    out.append(f"    WHAT (guessed, names only): {nm}"
               + (f", owned by {own}" if own else "")
               + f", binds {', '.join(list(r.writes)[:6])}")
    out.append(f"    HOW  reads {', '.join(list(r.reads)[:n])}")
    out.append(f"         ops   {', '.join(f'{k}x{v}' for k, v in r.ops.most_common(n))}")
    out.append(f"         calls {', '.join(list(r.calls)[:n]) or '-'}")
    out.append(f"    WHY  nesting depth {e.depth()}, {e.size()} nodes")
    for k in e.kids[:6]:
        g = " > ".join(k.guard) or "(always)"
        out.append(f"         line {k.line:4d} {k.kind:5s} {k.name:10s} when {g}")
        if k.kids:
            for kk in k.kids[:3]:
                g2 = " > ".join(kk.guard) or "(always)"
                out.append(f"           {kk.line:4d} {kk.kind:5s} {kk.name:10s}"
                           f" when {g2}")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", required=True)
    ap.add_argument("--show", default="")
    ap.add_argument("--rounds", type=int, default=12)
    ap.add_argument("--out", default="")
    a = ap.parse_args()

    files, funcs, owner = read_project(a.root)
    edges, unresolved = link(funcs)
    print("  settling the environment (fixpoint):")
    settled = settle(funcs, edges, max_rounds=a.rounds)

    d = [f.depth() for f in funcs.values()]
    s = [f.size() for f in funcs.values()]
    print(f"\n  branching flow graphs: median depth {statistics.median(d):.0f}, "
          f"max {max(d)}; median {statistics.median(s):.0f} nodes, max {max(s)}")
    fd = [f.depth() for f in files.values()]
    print(f"  files as the same type: median depth {statistics.median(fd):.0f}, "
          f"{len(files)} of them")

    if a.show:
        keys = [k for k in funcs if a.show in k]
        for k in keys[:3]:
            print()
            print(describe(funcs[k], funcs, owner))
            r = settled[k]
            print(f"    AFTER LINKAGE it also reads: "
                  f"{', '.join(list(set(r.reads) - set(funcs[k].rolled().reads))[:10])}")
    if a.out:
        json.dump({"unresolved": dict(unresolved.most_common(60))},
                  open(a.out, "w", encoding="utf-8"), indent=1)
        print(f"\n  wrote {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
