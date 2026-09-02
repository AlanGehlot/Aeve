"""vocab -- a component's VOCABULARY, not a list of things bound inside it.

`declared_in` answers "where is this name written". That is binding-level, and
it is the wrong question twice over:

  * `self` is a parameter of every method, so it is recorded as a member of
    thousands of containers and makes everything look related to everything.
    A name bound ONLY as a parameter is not a member of anything -- which is
    already written down in `c2e_web.tok_weight`, waiting on a runtime it does
    not actually need for the ast path.
  * a class's real vocabulary is what it TALKS ABOUT: its methods, the
    attributes it sets on itself, the names those methods use, the types it
    constructs. None of that is "bound inside the class body".

RESOLUTION WITHOUT A TYPE CHECKER. Three rules cover most of it:

  1  `self.foo` inside class C belongs to C. No inference needed -- `self` in a
     method IS the class, so attribute ownership is free.
  2  `b = Board(...)` then `b.move()` -- one local assignment, no dataflow.
  3  `def f(self, player: Player)` -- the annotation states the type outright.
"""
from __future__ import annotations

import ast
import os
from collections import defaultdict


class V(ast.NodeVisitor):
    def __init__(self):
        self.cls = []
        self.fn = []
        self.params = []          # names bound ONLY as parameters, per scope
        self.local_type = [{}]    # var -> class, from `b = Board(...)`
        self.vocab = defaultdict(set)   # component -> the words it speaks
        self.calls = defaultdict(set)   # component -> what it calls/references

    def _add(self, name):
        for c in self.cls:
            self.vocab[c.lower()].add(str(name).lower())
        if self.fn:
            self.vocab[self.fn[-1].lower()].add(str(name).lower())

    def visit_ClassDef(self, n):
        self.cls.append(n.name)
        for b in n.bases:                      # a base class is vocabulary
            if isinstance(b, ast.Name):
                self._add(b.id)
        self.generic_visit(n)
        self.cls.pop()

    def _fn(self, n):
        self.fn.append(n.name)
        self._add(n.name)                      # the method name IS vocabulary
        ps = set()
        for a in list(n.args.args) + list(n.args.kwonlyargs):
            ps.add(a.arg)
            #: RULE 3 -- the annotation states the type, so it is vocabulary
            #: even though the parameter NAME is not.
            ann = getattr(a, "annotation", None)
            if isinstance(ann, ast.Name):
                self._add(ann.id)
            elif isinstance(ann, ast.Attribute):
                self._add(ann.attr)
        self.params.append(ps)
        self.local_type.append({})
        self.generic_visit(n)
        self.local_type.pop()
        self.params.pop()
        self.fn.pop()
    visit_FunctionDef = _fn
    visit_AsyncFunctionDef = _fn

    def visit_Assign(self, n):
        #: RULE 2 -- `b = Board(...)` gives `b` a type, locally and cheaply.
        if isinstance(n.value, ast.Call):
            f = n.value.func
            cname = f.id if isinstance(f, ast.Name) else \
                (f.attr if isinstance(f, ast.Attribute) else None)
            if cname and cname[:1].isupper():
                for t in n.targets:
                    if isinstance(t, ast.Name):
                        self.local_type[-1][t.id] = cname
                    elif isinstance(t, ast.Attribute):
                        self.local_type[-1][t.attr] = cname
                self._add(cname)
        self.generic_visit(n)

    def visit_Call(self, n):
        f = n.func
        nm = f.id if isinstance(f, ast.Name) else \
            (f.attr if isinstance(f, ast.Attribute) else None)
        if nm:
            for c in self.cls:
                self.calls[c.lower()].add(nm.lower())
            if self.fn:
                self.calls[self.fn[-1].lower()].add(nm.lower())
        self.generic_visit(n)

    def visit_Attribute(self, n):
        v = n.value
        #: RULE 1 -- `self.foo` inside C belongs to C. Free resolution.
        if isinstance(v, ast.Name) and v.id in ("self", "cls"):
            self._add(n.attr)
        elif isinstance(v, ast.Name) and v.id in self.local_type[-1]:
            owner = self.local_type[-1][v.id].lower()
            self.vocab[owner].add(n.attr.lower())
            self._add(n.attr)
        else:
            self._add(n.attr)
        self.generic_visit(n)

    def visit_Name(self, n):
        #: A PARAMETER NAME IS NOT VOCABULARY. This is the `self` fix, and it
        #: removes the single largest source of false relatedness.
        if self.params and n.id in self.params[-1]:
            return
        if n.id in ("self", "cls"):
            return
        self._add(n.id)


def build(root, verbose=True, hops=0, cap=400):
    """-> (contains, container). Same shape `c2e_web` already uses.

    `hops` adds SUBLINKERS: the vocabulary of whatever a component CALLS, so
    a token reaches not only its own component's words but the words of the
    functions that component uses. One hop is `main` -> `_parse_program`; two
    reaches `peek`. It widens context deliberately -- `cap` stops a hub from
    absorbing the whole project.
    """
    contains = defaultdict(set)
    calls = defaultdict(set)
    for dp, _dn, fn in os.walk(root):
        for f in fn:
            if not f.endswith(".py"):
                continue
            try:
                t = ast.parse(open(os.path.join(dp, f), encoding="utf-8",
                                   errors="replace").read())
            except Exception:                                  # noqa: BLE001
                continue
            v = V()
            v.visit(t)
            for k, s in v.vocab.items():
                contains[k] |= {x for x in s if len(x) > 1}
            for k, s in v.calls.items():
                calls[k] |= s
    #: SUBLINKERS. A component's words, plus the words of what it calls.
    for _h in range(max(0, hops)):
        grown = {}
        for c, own in contains.items():
            if len(own) >= cap:
                continue
            extra = set()
            for callee in calls.get(c, ()):
                extra |= contains.get(callee, set())
                if len(own) + len(extra) >= cap:
                    break
            if extra:
                grown[c] = own | extra
        contains.update(grown)

    container = defaultdict(set)
    for c, names in contains.items():
        for n in names:
            container[n].add(c)
    if verbose:
        import statistics
        sz = [len(v) for v in contains.values()] or [0]
        print(f"  vocab: {len(contains):,} components, median {statistics.median(sz):.0f}"
              f" words, max {max(sz)}; {len(container):,} names placed")
        print(f"    'self' in {len(container.get('self', ()))} components"
              f"   (binding-level had 344)")
    return dict(contains), dict(container)
