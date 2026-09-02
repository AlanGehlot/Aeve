"""linker -- every symbol in a project, and every edge between them.

WHY THIS EXISTS. `c2e_web.declared_in` answers "where is this name written",
which is BINDING level and wrong twice: `self` is a parameter of every method,
so it appears to be a member of every container; and a class's real vocabulary
is what it TALKS ABOUT -- its methods, the attributes it sets, the types it
constructs, the functions it calls -- none of which is "bound in the class
body". `vocab.py` fixed the first. This fixes the rest, and adds the edges the
ranker needs to ask context questions instead of spelling questions.

WHAT IS A SYMBOL
    module    a file
    class     a class definition
    function  a module-level def
    method    a def inside a class
    param     a declared parameter
    var       a local or module-level assignment target
    attr      `self.x = ...`, owned by the enclosing class
    alias     an imported name, resolved to its definition when possible

WHAT IS AN EDGE
    contains    scope -> the symbols defined inside it
    uses        scope -> every name it reads
    calls       scope -> what it calls, resolved across files where possible
    inherits    class -> its bases
    typeof      var/param -> the class it is annotated as or constructed from
    imports     module -> (module, name)
    attr_of     attribute -> its owning class

RESOLUTION WITHOUT A TYPE CHECKER. Four rules cover most real code:

  1  `self.foo` inside class C belongs to C. No inference: `self` in a method
     IS the class.
  2  `b = Board(...)` then `b.move()` -- one local assignment, no dataflow.
  3  `def f(self, p: Player)` -- the annotation states the type outright.
  4  `from .board import Board` -- the import says which file `Board` is in,
     so `b.move()` reaches `board.py::Board::move` and not every `move` in the
     project.

WHAT IT IS FOR. `contains`/`container` in the shape `c2e_web` already consumes,
but built at RESOLUTION level; plus `context()`, which answers "what else is
this function about" for a ranker that needs to tell one `index` from another.
"""
from __future__ import annotations

import ast
import os
from collections import defaultdict

#: Never vocabulary: they are grammar, not subject matter.
NOISE = {"self", "cls", "args", "kwargs", "_", "__", "e", "ex", "i", "j", "k",
         "n", "x", "y", "v", "s", "t", "f"}


class Scope:
    __slots__ = ("kind", "name", "qname", "file", "line", "parent",
                 "defines", "uses", "calls", "bases", "types", "attrs")

    def __init__(self, kind, name, qname, file, line, parent):
        self.kind, self.name, self.qname = kind, name, qname
        self.file, self.line, self.parent = file, line, parent
        self.defines = set()      # names bound here (not parameters)
        self.uses = set()         # names read here
        self.calls = set()        # names called here
        self.bases = set()        # class bases
        self.types = {}           # local name -> class name (rules 2 and 3)
        self.attrs = set()        # self.x written here

    def __repr__(self):
        return f"<{self.kind} {self.qname}>"


class FileVisitor(ast.NodeVisitor):
    """One pass per file. The scope stack is the whole trick: a name's owner is
    whatever scope is open when it is bound."""

    def __init__(self, rel, out):
        self.rel = rel
        self.out = out
        mod = Scope("module", rel.rsplit("/", 1)[-1][:-3], rel, rel, 0, None)
        self.stack = [mod]
        out[rel] = mod
        self.imports = {}         # local alias -> "module.Name"

    # ---- scope bookkeeping ------------------------------------------------
    @property
    def cur(self):
        return self.stack[-1]

    def cls_scope(self):
        for s in reversed(self.stack):
            if s.kind == "class":
                return s
        return None

    def _push(self, kind, name, line):
        parent = self.cur
        qname = f"{parent.qname}::{name}" if parent.kind != "module" \
            else f"{self.rel}::{name}"
        s = Scope(kind, name, qname, self.rel, line, parent)
        self.out[qname] = s
        parent.defines.add(name)
        self.stack.append(s)
        return s

    # ---- definitions ------------------------------------------------------
    def visit_ClassDef(self, node):
        s = self._push("class", node.name, node.lineno)
        for b in node.bases:
            nm = _name_of(b)
            if nm:
                s.bases.add(nm)
                self.cur.uses.add(nm)
        self.generic_visit(node)
        self.stack.pop()

    def _func(self, node):
        kind = "method" if self.cur.kind == "class" else "function"
        s = self._push(kind, node.name, node.lineno)
        a = node.args
        for arg in list(a.posonlyargs) + list(a.args) + list(a.kwonlyargs) + \
                [x for x in (a.vararg, a.kwarg) if x]:
            #: A PARAMETER IS NOT VOCABULARY. It is the caller's word, not
            #: this function's subject -- and `self` as a member of 344
            #: containers is what made everything look related to everything.
            if arg.arg not in NOISE:
                s.uses.add(arg.arg)
            t = _name_of(getattr(arg, "annotation", None))
            if t:
                s.types[arg.arg] = t          # rule 3
                s.uses.add(t)
        rt = _name_of(node.returns)
        if rt:
            s.uses.add(rt)
        self.generic_visit(node)
        self.stack.pop()

    visit_FunctionDef = _func
    visit_AsyncFunctionDef = _func

    # ---- bindings ---------------------------------------------------------
    def visit_Assign(self, node):
        cls = _name_of(node.value.func) if isinstance(node.value, ast.Call) \
            else None
        for t in node.targets:
            self._bind(t, cls)
        self.generic_visit(node)

    def visit_AnnAssign(self, node):
        self._bind(node.target, _name_of(node.annotation))
        self.generic_visit(node)

    def visit_AugAssign(self, node):
        self._bind(node.target, None)
        self.generic_visit(node)

    def visit_For(self, node):
        self._bind(node.target, None)
        self.generic_visit(node)

    def visit_comprehension(self, node):
        self._bind(node.target, None)
        self.generic_visit(node)

    def visit_withitem(self, node):
        if node.optional_vars is not None:
            self._bind(node.optional_vars, None)
        self.generic_visit(node)

    def visit_ExceptHandler(self, node):
        if node.name:
            self.cur.defines.add(node.name)
        self.generic_visit(node)

    def _bind(self, target, cls):
        if isinstance(target, ast.Name):
            if target.id not in NOISE:
                self.cur.defines.add(target.id)
            if cls:
                self.cur.types[target.id] = cls      # rule 2
        elif isinstance(target, ast.Attribute):
            #: RULE 1. `self.pieces = []` inside Board makes `pieces` part of
            #: Board's vocabulary, wherever in the class it is written.
            if isinstance(target.value, ast.Name) and target.value.id in ("self", "cls"):
                c = self.cls_scope()
                if c is not None:
                    c.attrs.add(target.attr)
                    c.defines.add(target.attr)
            else:
                self.cur.uses.add(target.attr)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for e in target.elts:
                self._bind(e, None)

    # ---- imports ----------------------------------------------------------
    def visit_Import(self, node):
        for a in node.names:
            local = (a.asname or a.name).split(".")[0]
            self.imports[local] = a.name
            self.cur.defines.add(local)

    def visit_ImportFrom(self, node):
        mod = node.module or ""
        for a in node.names:
            local = a.asname or a.name
            #: RULE 4. The import states the file, so a call on this name is
            #: not ambiguous with every same-named def in the project.
            self.imports[local] = f"{mod}.{a.name}" if mod else a.name
            self.cur.defines.add(local)

    # ---- uses -------------------------------------------------------------
    def visit_Name(self, node):
        if isinstance(node.ctx, ast.Load) and node.id not in NOISE:
            self.cur.uses.add(node.id)

    def visit_Attribute(self, node):
        if isinstance(node.value, ast.Name) and node.value.id in ("self", "cls"):
            c = self.cls_scope()
            if c is not None:
                c.defines.add(node.attr)
        self.cur.uses.add(node.attr)
        self.generic_visit(node)

    def visit_Call(self, node):
        nm = _name_of(node.func)
        if nm:
            self.cur.calls.add(nm)
            self.cur.uses.add(nm)
        if isinstance(node.func, ast.Attribute) and \
                isinstance(node.func.value, ast.Name):
            recv = node.func.value.id
            #: RULES 2 AND 3 PAYING OFF: `b.move()` where `b = Board(...)`
            #: resolves to Board's method, not to every `move` anywhere.
            owner = self.cur.types.get(recv)
            if owner:
                self.cur.calls.add(f"{owner}.{node.func.attr}")
        self.generic_visit(node)


def _name_of(node):
    """Best-effort dotted name for an expression used as a name."""
    if node is None:
        return None
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Subscript):
        return _name_of(node.value)
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value if node.value.isidentifier() else None
    return None


def _parse_one(arg):
    """One file -> plain dicts. TOP LEVEL and PICKLABLE, because Windows spawns
    workers rather than forking, and a closure or a bound method cannot cross
    that boundary. Scope objects carry `parent` links, so they are flattened to
    `parent_qname` here and rebuilt in the parent process."""
    path, rel = arg
    try:
        tree = ast.parse(open(path, encoding="utf-8", errors="replace").read())
    except Exception:                                          # noqa: BLE001
        return rel, []
    scopes = {}
    FileVisitor(rel, scopes).visit(tree)
    out = []
    for q, s in scopes.items():
        out.append((q, s.kind, s.name, s.file, s.line,
                    s.parent.qname if s.parent is not None else None,
                    sorted(s.defines), sorted(s.uses), sorted(s.calls),
                    sorted(s.bases), sorted(s.attrs), dict(s.types)))
    return rel, out


def build(root, skip_tests=True, verbose=True, workers=None, cache=True):
    """-> Linker over every .py file under `root`.

    Parsed in parallel and cached to disk: the pipeline pauses for a model and
    is re-run to resume, so this was being paid on every resume.
    """
    import fastbuild

    def _do():
        jobs = []
        for path in fastbuild.py_files(root):
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            base = os.path.basename(rel).lower()
            if skip_tests and ("test" in base or "/tests/" in "/" + rel):
                continue
            jobs.append((path, rel))
        return fastbuild.pmap(_parse_one, jobs, workers=workers,
                              verbose=verbose, label="linker")

    if cache:
        rows = fastbuild.cached("linker", root, _do,
                                extra=f"skip_tests={skip_tests}", verbose=verbose)
    else:
        rows = _do()

    scopes = {}
    pending = []
    for _rel, items in rows:
        for (q, kind, name, file, line, pq, defines, uses, calls,
             bases, attrs, types) in items:
            sc = Scope(kind, name, q, file, line, None)
            sc.defines = set(defines); sc.uses = set(uses)
            sc.calls = set(calls); sc.bases = set(bases)
            sc.attrs = set(attrs); sc.types = dict(types)
            scopes[q] = sc
            pending.append((q, pq))
    for q, pq in pending:
        if pq is not None:
            scopes[q].parent = scopes.get(pq)
    return Linker(scopes, verbose=verbose)


class Linker:
    def __init__(self, scopes, verbose=True):
        self.scopes = scopes
        #: name -> the scopes that DEFINE it. This is what makes a call
        #: resolvable and a token disambiguable.
        self.defined_in = defaultdict(set)
        for q, s in scopes.items():
            for n in s.defines:
                self.defined_in[n].add(q)
            if s.kind in ("class", "function", "method"):
                self.defined_in[s.name].add(q)
        #: THE RANKER SPEAKS `rel::name`, NOT `rel::Class::name`.
        #:
        #: `web.func_of` gives a line the name of its innermost def, so a
        #: candidate key is `parser/parser.py::expect`. This linker qualifies a
        #: method by its class -- `parser/parser.py::Parser::expect`. Without
        #: this index `context()` silently returned the empty set for EVERY
        #: method in the project, which is most of the code, and the caller
        #: could not tell that from "this function has no context".
        self.by_short = defaultdict(list)
        for q, s in scopes.items():
            if s.kind in ("function", "method", "class"):
                self.by_short[f"{s.file}::{s.name}"].append(q)
        if verbose:
            k = defaultdict(int)
            for s in scopes.values():
                k[s.kind] += 1
            print("  linker: " + ", ".join(f"{v} {n}" for n, v in
                                           sorted(k.items(), key=lambda x: -x[1])))

    # ---- the vocabulary view, in the shape c2e_web consumes ---------------
    def vocab(self, hops=0, cap=400):
        """-> (contains, container). A scope's vocabulary is what it DEFINES,
        USES and CALLS -- everything it is about, not everything bound in it.

        `hops` adds the vocabulary of what it calls: `main` -> `_parse_program`
        -> `peek`. It widens deliberately; `cap` stops a hub swallowing the
        project."""
        contains = {}
        for q, s in self.scopes.items():
            key = s.name if s.kind != "module" else s.qname
            v = {w for w in (s.defines | s.uses | s.calls | s.attrs | s.bases)
                 if len(w) > 1 and w not in NOISE}
            if not v:
                continue
            contains.setdefault(key, set()).update(v)
        for _h in range(max(0, hops)):
            grown = {}
            for q, s in self.scopes.items():
                key = s.name if s.kind != "module" else s.qname
                own = contains.get(key)
                if not own or len(own) >= cap:
                    continue
                extra = set()
                for callee in s.calls:
                    extra |= contains.get(callee.rsplit(".", 1)[-1], set())
                    if len(own) + len(extra) >= cap:
                        break
                if extra:
                    grown[key] = own | extra
            contains.update(grown)
        container = defaultdict(set)
        for c, names in contains.items():
            for n in names:
                container[n].add(c)
        return contains, dict(container)

    # ---- the question a ranker actually wants to ask ----------------------
    def resolve(self, key):
        """`rel::name` or a full qname -> every scope it could mean."""
        if key in self.scopes:
            return [key]
        return list(self.by_short.get(key, ()))

    def context(self, qname, hops=1, cap=300):
        """Everything this scope is about: its own vocabulary, its class's, and
        what it calls, out to `hops`."""
        start = self.resolve(qname)
        if not start:
            return set()
        seen = set()
        frontier = set(start)
        for _ in range(max(1, hops) + 1):
            nxt = set()
            for q in frontier:
                sc = self.scopes.get(q)
                if sc is None:
                    continue
                seen |= (sc.defines | sc.uses | sc.calls | sc.attrs)
                if sc.parent is not None:
                    seen |= sc.parent.attrs
                for c in sc.calls:
                    nxt |= self.defined_in.get(c.rsplit(".", 1)[-1], set())
                if len(seen) > cap:
                    break
            frontier = nxt - set(start)
            if not frontier or len(seen) > cap:
                break
        return {w for w in seen if len(w) > 1 and w not in NOISE}

    def where_used(self, name):
        return {q for q, s in self.scopes.items()
                if name in s.uses or name in s.calls}
