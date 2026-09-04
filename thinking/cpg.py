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
import re
from collections import Counter, defaultdict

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


def _self_attrs(t):
    """`self.x` (and `self.x.y`) -> ["x"]; anything else -> []."""
    out = []
    if isinstance(t, (ast.Tuple, ast.List)):
        for e in t.elts:
            out += _self_attrs(e)
        return out
    #: `self.annotations[alias] = x` is a write to `annotations`, and it is
    #: how a dict-shaped piece of state is almost always changed. Unwrap
    #: subscripts and attribute chains until `self.X` is either there or not.
    while isinstance(t, (ast.Subscript, ast.Starred)) or (
            isinstance(t, ast.Attribute) and not (
                isinstance(t.value, ast.Name) and t.value.id in ("self", "cls"))):
        t = t.value if not isinstance(t, ast.Starred) else t.value
    if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) \
            and t.value.id in ("self", "cls"):
        out.append(t.attr)
    return out


#: ONE GRAPH, ANY LANGUAGE.
#:
#: `ast` is exact for Python, validated across the whole SWE-bench run, and the
#: only place `self.x` mutation detection has a reliable convention -- so it
#: keeps the `.py` path. Everything else goes through tree-sitter, which the
#: language pack ships parsers for in 371 languages.
#:
#: Before this dispatch existed, `decisions()` returned an empty graph for any
#: non-Python file: measured on a C++ file the corpus indexed fine, 0 functions,
#: 0 decisions, 0 vars, 0 mutates. The candidate reached the model as a bare
#: name. After: brainfuck.cpp 4 functions / 26 decisions, ast_eval.cpp 11 / 30,
#: regex.cpp 15 / 31, and `mutates` names the state each method writes.
def _ts(path):
    try:
        import tsgraph
        return tsgraph
    except Exception:                                          # noqa: BLE001
        return None


def _targets(t):
    """assignment target -> the names it binds, `self.` stripped."""
    if isinstance(t, ast.Name):
        return [t.id]
    if isinstance(t, ast.Attribute):
        return [t.attr]
    if isinstance(t, (ast.Tuple, ast.List)):
        out = []
        for e in t.elts:
            out += _targets(e)
        return out
    return []


def decisions(path):
    """-> dec, sig, vars, mutates, class  -- for any language with a grammar.

    A DECISION is a predicate that can be mutated into a bug: a comparison, a
    boolean guard, a loop bound. Everything else is skipped, which is where the
    token saving comes from and also where the capability filter lives.
    """
    if not str(path).lower().endswith(".py"):
        ts = _ts(path)
        return ts.decisions(path) if ts else ({}, {}, {}, {}, {})
    try:
        src = open(path, encoding="utf-8", errors="replace").read()
        tree = ast.parse(src)
    except Exception:                                          # noqa: BLE001
        #: a .py that does not parse still has a grammar that can read it
        ts = _ts(path)
        return ts.decisions(path) if ts else ({}, {}, {}, {}, {})
    out = defaultdict(list)
    sig = {}
    #: WHAT THE FUNCTION IS ABOUT, NOT WHAT IT DECIDES.
    #:
    #: A signature plus a list of predicates says how a function BEHAVES and
    #: almost nothing about what it HANDLES. Two functions called `_process`
    #: with `if not x: return` are indistinguishable in that view, and the
    #: model was being asked to choose between forty of them. The nouns a
    #: function writes down -- its locals, the attributes it sets on self, the
    #: keys it indexes with -- are the cheapest available statement of subject
    #: matter, and they are exactly the words a bug report is written in.
    #:
    #: NAMES ONLY. No values, no right-hand sides. A name is ~1 token and
    #: cannot be wrong; a value is a whole expression and is often a literal
    #: the reader must then evaluate.
    names = defaultdict(dict)          # fn -> {name: None}, insertion-ordered
    #: WHAT THE FUNCTION CHANGES, AS OPPOSED TO WHAT IT MENTIONS.
    #:
    #: In a god-class every method reads the same state, so "touches
    #: self.annotations" separates nothing. What separates them is which part
    #: of that state each one WRITES: a report about annotations coming out
    #: wrong is about a method that assigns to `self.annotations`, not the
    #: forty that read it.
    #:
    #: TWO STRUCTURAL TESTS, NO METHOD-NAME LIST. A list of mutating method
    #: names (`append`, `update`, `add`) would be English hardcoded into a
    #: polyglot pipeline. Instead:
    #:   1  `self.X` in a Store or Del context -- the AST says it is a target.
    #:   2  `self.X.m(...)` as a bare expression statement -- the return value
    #:      is discarded, so the call can only have been made for its effect.
    #: Both are properties of the tree, not of any language's vocabulary.
    muts = defaultdict(dict)           # fn -> {self-attribute: None}
    #: WHICH CLASS A METHOD BELONGS TO. Fifteen candidates from one file, all
    #: methods of the same god-class, are fifteen views of ONE piece of state.
    #: Saying so once at the top of the group is what lets a reader compare
    #: them; a flat list of names makes them look like fifteen unrelated
    #: functions that happen to share a file.
    cls_of = {}
    #: A SEPARATE CLASS STACK. `stack` holds any enclosing scope, so a nested
    #: `def` inside a method was being recorded with that METHOD as its class
    #: -- the map showed `class get_select: get_select_from_parent`, which is
    #: not a class and tells a reader something false about shared state.
    cstack = []
    stack = []

    class V(ast.NodeVisitor):
        #: A TOP-LEVEL BINDING IS A DEFINITION, ON THE `ast` PATH TOO.
        #:
        #: The tree-sitter path already treats `name = {...}` as a scope, and
        #: `func_of` therefore reports lines inside a module-level dict as
        #: belonging to it. Without the same rule here the graph had no entry
        #: under that name, so the model was handed a candidate called
        #: `python_grammar` with no decisions, no vars and no class -- the
        #: exact bare-name failure the polyglot work was fixing.
        #:
        #: Measured on the file that prompted it: `generate_grammars.py` is 417
        #: lines and zero `def`s, and four planted bugs live inside its
        #: `python_grammar` dict.
        def visit_Module(self, node):
            for stmt in node.body:
                tgt = None
                if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 \
                        and isinstance(stmt.targets[0], ast.Name):
                    tgt = stmt.targets[0].id
                elif isinstance(stmt, ast.AnnAssign) and \
                        isinstance(stmt.target, ast.Name):
                    tgt = stmt.target.id
                if tgt and not tgt.startswith("__"):
                    stack.append(tgt)
                    sig.setdefault(tgt, "  [module-level binding]")
                    cls_of.setdefault(tgt, "")
                    #: THE ENTRIES ARE THE ROWS. Same reason as the
                    #: tree-sitter path: a binding with no rows under it is a
                    #: bare name, and a bare name loses to any function.
                    val = getattr(stmt, "value", None)
                    if isinstance(val, ast.Dict):
                        for kk, vv in zip(val.keys, val.values):
                            if kk is None:
                                continue
                            out[tgt].append(
                                (getattr(kk, "lineno", stmt.lineno),
                                 _short(kk, 24) + ": " + _short(vv, 46),
                                 ["entry"], "entry"))
                    self.generic_visit(stmt)
                    stack.pop()
                else:
                    self.visit(stmt)

        def _fn(self, node):
            #: only a real enclosing ClassDef, and only the innermost one
            cls_of[node.name] = cstack[-1] if cstack and stack \
                and stack[-1] == cstack[-1] else ""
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
            cstack.append(node.name)
            self.generic_visit(node)
            cstack.pop()
            stack.pop()

        def _here(self):
            return stack[-1] if stack else ""

        def _name(self, *ws):
            fn = self._here()
            if not fn:
                return
            for w in ws:
                if w and not w.startswith("__") and len(w) > 1:
                    names[fn].setdefault(w, None)

        def _mut(self, *ws):
            fn = self._here()
            if not fn:
                return
            for w in ws:
                if w and not w.startswith("__"):
                    muts[fn].setdefault(w, None)

        def visit_Assign(self, node):
            for t in node.targets:
                self._name(*_targets(t))
                self._mut(*_self_attrs(t))
            self.generic_visit(node)

        def visit_Delete(self, node):
            for t in node.targets:
                self._mut(*_self_attrs(t))
            self.generic_visit(node)

        def visit_Expr(self, node):
            #: RULE 2 -- a call whose value nobody keeps was made for effect.
            v = node.value
            if isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute):
                self._mut(*_self_attrs(v.func.value))
            self.generic_visit(node)

        def visit_AnnAssign(self, node):
            self._name(*_targets(node.target))
            self._mut(*_self_attrs(node.target))
            self.generic_visit(node)

        def visit_AugAssign(self, node):
            self._name(*_targets(node.target))
            self._mut(*_self_attrs(node.target))
            self.generic_visit(node)

        def visit_Attribute(self, node):
            #: `self.x` is state. It outlives the call, so a wrong one is a
            #: bug a user sees later, and it names a THING the component owns.
            if isinstance(node.value, ast.Name) and node.value.id in ("self", "cls"):
                self._name(node.attr)
            self.generic_visit(node)

        def visit_Subscript(self, node):
            #: a constant key is a noun: d["timeout"], row["status"].
            sl = node.slice
            if isinstance(sl, ast.Constant) and isinstance(sl.value, str):
                self._name(sl.value)
            self.generic_visit(node)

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
    return (dict(out), sig, {k: list(v) for k, v in names.items()},
            {k: list(v) for k, v in muts.items()}, dict(cls_of))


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


def tree(pool, root, meta=None, cap=None, facts=None):
    """THE WHOLE POOL, AS A SHAPE: directory -> file -> class -> methods.

    `fold` showed a file's candidate COUNT and four of its names, so the model
    chose files from a four-name sample of their contents -- and on a
    god-class file those four say nothing, because every method there looks
    alike. The map below hides nothing: every candidate appears, under the
    class that owns it, with its local rank.

    IT IS NOT MORE EXPENSIVE. `fold` already spent four names per file, and a
    pool concentrated in a few files spends them on the same files over and
    over. Listing all 400 once, grouped, costs about what listing 4-per-file
    cost -- and a name under `class Query` carries the fact that it shares
    state with its neighbours, which a flat name does not.

    `meta` is {key: {"class": ..., "mutates": [...]}}; without it the tree
    still renders, one level shallower.

    `facts` is {rel: [sentence, ...]} -- the strongest cross-file evidence
    about each file, printed under its header as `! ...` lines. THE MAP IS
    THE SELECTIVE STAGE AND USED TO SEE THE LEAST: names, a rank, entry keys.
    The facts the pipeline computes (a value that disagrees with sibling
    tables, a literal where the corpus writes another, a path that does not
    exist) were only ever rendered in pass 2, after selection had happened.
    The stage that chooses now sees what the stage that names sees.
    """
    meta = meta or {}
    #: `meta` is keyed by the pool's full key; the renderer works per file, so
    #: index it by `basename::name` too.
    meta = dict(meta)
    for k, v in list(meta.items()):
        meta.setdefault(f"{os.path.basename(k.split('::')[0])}::"
                        f"{k.split('::', 1)[-1]}", v)
    by = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    best = defaultdict(lambda: 10 ** 9)
    nfile = Counter()
    for key, rank in pool:
        rel, fn = key.split("::", 1)
        folder = os.path.dirname(rel) or "."
        cls = (meta.get(key) or {}).get("class", "") or ""
        by[folder][os.path.basename(rel)][cls].append((fn, rank))
        best[(folder, os.path.basename(rel))] = min(
            best[(folder, os.path.basename(rel))], rank)
        nfile[(folder, os.path.basename(rel))] += 1
        best[folder] = min(best[folder], rank)
    lines = []
    for folder in sorted(by, key=lambda f: best[f]):
        tot = sum(nfile[k] for k in nfile if k[0] == folder)
        lines.append(f"{folder}/   {tot} candidates, best #{best[folder]}")
        for fname in sorted(by[folder], key=lambda f: best[(folder, f)]):
            n = nfile[(folder, fname)]
            lines.append(f"  {fname}   {n} cand, best #{best[(folder, fname)]}")
            rel = fname if folder == "." else f"{folder}/{fname}"
            for fx in ((facts or {}).get(rel) or [])[:3]:
                lines.append(f"    ! {fx}")
            groups = by[folder][fname]
            for cls in sorted(groups, key=lambda c: (c == "", c)):
                fns = sorted(groups[cls], key=lambda x: x[1])
                if cap:
                    fns = fns[:cap]
                #: A BINDING'S KEYS ARE ITS METHOD NAMES.
                #:
                #: A class earns a header and a list of members; a module-level
                #: `name = {...}` was rendered as a bare name, so a report about
                #: generated Python types picked the file called `generator.py`
                #: over the dict literally named `python_grammar`. The keys say
                #: what the table is FOR, at a few tokens each.
                def _lab(f, r):
                    e = ((meta.get(f"{fname}::{f}") or {}).get("entries") or [])
                    return (f"{f} #{r}" if not e else
                            f"{f} #{r} {{{', '.join(e[:12])}}}")
                names = ", ".join(_lab(f, r) for f, r in fns)
                head = f"    class {cls}: " if cls else "    "
                #: wrap so a hundred-method class does not become one line
                cur = head
                for piece in names.split(", "):
                    if len(cur) + len(piece) > 100:
                        lines.append(cur.rstrip())
                        cur = "      " + piece + ", "
                    else:
                        cur += piece + ", "
                lines.append(cur.rstrip().rstrip(","))
    return "\n".join(lines)


def render(pool, root, web, link=None, oddity_of=None, cap_funcs=80,
           max_dec=6, max_vars=10, max_muts=6):
    """pool: [(key, rank)] in rank order -> one indented text block.

    GROUPED BY CLASS, NOT ONLY BY FILE. Fifteen candidates from `query.py` are
    fifteen methods of one `Query` object sharing one piece of state, and a
    reader who does not know that is comparing them as if they were unrelated.
    The class header says it once.
    """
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
            path = os.path.join(root, folder, fname) if folder != "." \
                else os.path.join(root, fname)
            dec, sig, nms, mts, cls = decisions(path)
            here = sorted(tree[folder][fname], key=lambda x: x[1])
            #: order by class so a god-class's methods arrive together, and
            #: inside a class by the local rank, which is what `#n` reports.
            here.sort(key=lambda x: (cls.get(x[0], "") or "~", x[1]))
            shown_cls = None
            for fn, rank, rel in here:
                c = cls.get(fn, "")
                if c != shown_cls:
                    shown_cls = c
                    if c:
                        lines.append(f"    class {c}   "
                                     f"[the methods below share its state]")
                pad = "      " if c else "    "
                lines.append(f"{pad}{fn}{sig.get(fn,'')}   #{rank}")
                mu = (mts.get(fn) or [])[:max_muts]
                if mu:
                    #: WHAT IT CHANGES, FIRST. In a class where every method
                    #: reads the same state, the state each one WRITES is the
                    #: only thing that tells them apart.
                    lines.append(f"{pad}  mutates self.{', self.'.join(mu)}")
                ds = dec.get(fn, [])
                ds = sorted(ds, key=lambda d: -(oddity_of(rel, d[0]) if oddity_of else 0))
                for ln, text, gates, kind in ds[:max_dec]:
                    o = oddity_of(rel, ln) if oddity_of else 0.0
                    ostr = f"   odd {o:.2f}" if o else ""
                    lines.append(f"{pad}  L{ln}  {text}   -> {', '.join(gates)}{ostr}")
                if max_vars:
                    seen = set(re.findall(r"[A-Za-z_]\w*", fn + sig.get(fn, "")))
                    seen |= set(mts.get(fn) or ())
                    vs = [v for v in nms.get(fn, []) if v not in seen][:max_vars]
                    if vs:
                        lines.append(f"{pad}  vars {', '.join(vs)}")
                if link is not None:
                    sc = link.resolve(f"{rel}::{fn}")
                    if sc:
                        sco = link.scopes[sc[0]]
                        cal = sorted(x.rsplit('.', 1)[-1] for x in sco.calls)[:6]
                        if cal:
                            lines.append(f"{pad}  calls {', '.join(cal)}")
    return "\n".join(lines)
