"""A compact graph of the pool, for a model to reason over.

Handing a model 600 raw source lines costs ~15k tokens and asks it to do the
filtering that structure can do for free. This encodes what a debugger actually
reads: the DECISIONS and what they gate -- not function bodies.

    ludo/                                    8 files
      ai.py
        choose_move                 #3   (board, player, roll) -> Move|None
          L29  progress >= MAX_PROGRESS      -> return          odd 0.56
          L33  for m in legal                -> loop
          calls _would_capture, legal_moves
          called by play_ai_turn

WHAT IS DELIBERATELY ABSENT: imports, assignments that gate nothing, repeated
path prefixes, and raw scores. Rank is ordinal so the model treats retrieval as
an opinion rather than an authority.

CAPABILITY. A line with no decision and no effect the report could observe
cannot be the answer -- a constant assignment cannot hang or miscount. Those
lines are dropped here, which is both the filter and the compression.
"""
from __future__ import annotations

import ast
import os
from collections import defaultdict

#: What a decision GATES. The vocabulary is deliberately tiny -- these are the
#: only ways a mutated predicate becomes something a user can see.
RETURN, LOOP, RAISE, CALL, ASSIGN, BREAK, SKIP = (
    "return", "loop", "raise", "call", "assign", "break", "skip")


def _op(node):
    M = {ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">=",
         ast.Eq: "==", ast.NotEq: "!=", ast.Is: "is", ast.IsNot: "is not",
         ast.In: "in", ast.NotIn: "not in"}
    return M.get(type(node), "?")


def _short(node, cap=52):
    try:
        s = ast.unparse(node)
    except Exception:                                          # noqa: BLE001
        return "?"
    s = " ".join(s.split())
    return s if len(s) <= cap else s[:cap - 1] + "…"


def _gates(body):
    out = []
    for ch in body:
        for n in ast.walk(ch):
            if isinstance(n, ast.Return):
                out.append(RETURN)
            elif isinstance(n, (ast.Break, ast.Continue)):
                out.append(BREAK)
            elif isinstance(n, ast.Raise):
                out.append(RAISE)
            elif isinstance(n, (ast.Assign, ast.AugAssign)):
                out.append(ASSIGN)
            elif isinstance(n, ast.Call):
                out.append(CALL)
    seen, o = set(), []
    for x in out:
        if x not in seen:
            seen.add(x)
            o.append(x)
    return o[:3] or [SKIP]


def decisions(path):
    """-> {function name: [(line, text, gates, kind)]}, from the parse tree.

    A DECISION is a predicate that can be mutated into a bug: a comparison, a
    boolean guard, a loop bound. Everything else is skipped, which is where the
    token saving comes from and also where the capability filter lives.
    """
    try:
        src = open(path, encoding="utf-8", errors="replace").read()
        tree = ast.parse(src)
    except Exception:                                          # noqa: BLE001
        return {}, {}
    out = defaultdict(list)
    sig = {}
    stack = []

    class V(ast.NodeVisitor):
        def _fn(self, node):
            args = [a.arg for a in node.args.args if a.arg not in ("self", "cls")]
            ret = _short(node.returns, 18) if node.returns else ""
            sig[node.name] = f"({', '.join(args)})" + (f" -> {ret}" if ret else "")
            stack.append(node.name)
            self.generic_visit(node)
            stack.pop()

        visit_FunctionDef = _fn
        visit_AsyncFunctionDef = _fn

        def visit_ClassDef(self, node):
            stack.append(node.name)
            self.generic_visit(node)
            stack.pop()

        def _here(self):
            return stack[-1] if stack else ""

        def visit_If(self, node):
            fn = self._here()
            if fn:
                out[fn].append((node.test.lineno, _short(node.test),
                                _gates(node.body), "if"))
            self.generic_visit(node)

        def visit_While(self, node):
            fn = self._here()
            if fn:
                out[fn].append((node.lineno, _short(node.test),
                                [LOOP] + _gates(node.body), "while"))
            self.generic_visit(node)

        def visit_For(self, node):
            fn = self._here()
            if fn:
                out[fn].append((node.lineno,
                                f"for {_short(node.target,16)} in {_short(node.iter,24)}",
                                [LOOP] + _gates(node.body), "for"))
            self.generic_visit(node)

        def visit_Assert(self, node):
            fn = self._here()
            if fn:
                out[fn].append((node.lineno, _short(node.test), [RAISE], "assert"))
            self.generic_visit(node)

    V().visit(tree)
    return dict(out), sig


def fold(pool, root, cap_files=60, names=4):
    """THE MAP BEFORE THE TERRITORY.

    Rendering 900 functions costs ~40k tokens a case, which is more than
    reading the repository by hand. But a 900-function pool is not 900 equally
    plausible places -- it is a handful of components with a lot of functions
    each. So show the SHAPE first: folders, files, how many candidates each
    holds, its best rank and a few names. The model prunes to two or three
    files, and only those are ever expanded.

    ~800 tokens for a 900-function pool, against ~40,000. The expansion that
    follows is then the same size as a small project's, which is the point:
    cost is set by the ANSWER's size, not the repository's.
    """
    byfile = {}
    for key, rank in pool:
        rel, fn = key.split("::", 1)
        e = byfile.setdefault(rel, {"n": 0, "best": 10 ** 9, "names": []})
        e["n"] += 1
        e["best"] = min(e["best"], rank)
        if len(e["names"]) < names:
            e["names"].append(fn)
    byfolder = {}
    for rel, e in byfile.items():
        byfolder.setdefault(os.path.dirname(rel) or ".", []).append((rel, e))
    lines = []
    for folder in sorted(byfolder, key=lambda f: min(x[1]["best"] for x in byfolder[f])):
        fs = sorted(byfolder[folder], key=lambda x: x[1]["best"])
        tot = sum(x[1]["n"] for x in fs)
        lines.append(f"{folder}/   {len(fs)} files, {tot} candidates, best #{fs[0][1]['best']}")
        for rel, e in fs[:cap_files]:
            lines.append(f"  {os.path.basename(rel):32s} {e['n']:>4} cand  #{e['best']:<4} "
                         f"{', '.join(e['names'])}")
    return "\n".join(lines)


def render(pool, root, web, link=None, oddity_of=None, cap_funcs=80,
           max_dec=6):
    """pool: [(key, rank)] in rank order -> one indented text block."""
    tree = defaultdict(lambda: defaultdict(list))
    for key, rank in pool[:cap_funcs]:
        rel, fn = key.split("::", 1)
        folder = os.path.dirname(rel) or "."
        tree[folder][os.path.basename(rel)].append((fn, rank, rel))
    lines = []
    for folder in sorted(tree):
        lines.append(f"{folder}/")
        for fname in sorted(tree[folder]):
            lines.append(f"  {fname}")
            dec, sig = decisions(os.path.join(root, folder, fname)) \
                if folder != "." else decisions(os.path.join(root, fname))
            for fn, rank, rel in sorted(tree[folder][fname], key=lambda x: x[1]):
                lines.append(f"    {fn}{sig.get(fn,'')}   #{rank}")
                ds = dec.get(fn, [])
                ds = sorted(ds, key=lambda d: -(oddity_of(rel, d[0]) if oddity_of else 0))
                for ln, text, gates, kind in ds[:max_dec]:
                    o = oddity_of(rel, ln) if oddity_of else 0.0
                    ostr = f"   odd {o:.2f}" if o else ""
                    lines.append(f"      L{ln}  {text}   -> {', '.join(gates)}{ostr}")
                if link is not None:
                    sc = link.resolve(f"{rel}::{fn}")
                    if sc:
                        s = link.scopes[sc[0]]
                        cal = sorted(x.rsplit('.', 1)[-1] for x in s.calls)[:6]
                        if cal:
                            lines.append(f"      calls {', '.join(cal)}")
    return "\n".join(lines)
