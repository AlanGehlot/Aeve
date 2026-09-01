"""symbolic -- one function's execution paths, as ALGEBRA rather than as text.

WHAT THIS REPLACES, AND WHY IT HAD TO BE REPLACED

`advanced_symbolic_scorer.py` compared two functions by their sequence of
operation NAMES and then asked, per matched pair, whether two operand STRINGS
became equal after a regex renamed `VAR(...)` and `CALL(...)`. Three things were
wrong with that and all three cost accuracy:

  TRY WAS INVISIBLE.  `execute_stmts` handled Assign / Expr / Return / If /
  For / While / Raise and fell through on everything else -- so an `ast.Try`
  contributed no operation AND ITS BODY WAS NEVER WALKED. The motivating
  example in the module's own README is a try/except flow. Anything inside a
  `try`, `with`, `async with`, or a `match` simply did not exist.

  UNIFICATION WAS PER-OP, NOT PER-PATH.  Renaming was recomputed inside each
  comparison, so `f(a, b)` and `g(x, x)` could unify at one operation and
  contradict themselves at the next. Isomorphism is a property of a whole
  path -- one consistent bijection -- or it is not isomorphism.

  IT WAS QUADRATIC IN THE HOT LOOP.  Two `re.sub` passes ran for every matched
  operation of every (llm path, candidate path) pair, on every evaluation, and
  the tuner re-ran all of it for every candidate weight vector.

THE REPLACEMENT: PROPAGATE VALUES, CANONICALISE ONCE

Assignments substitute. Reading a name yields the expression that produced it,
so by the time control reaches `return total` the operand carries its whole
derivation -- `ARITH(Add, CALL(f0, v0), CONST(int))` -- and two functions with
completely different identifiers unify when the algebra agrees. That is the
data-flow isomorphism the design was reaching for; the old version had the
mechanism (`state.variables`) but threw the result away by matching on operation
names.

Canonicalisation happens ONCE per path, at the end, in one pass:

    strict   names kept          `CALL(connect, client)`
    iso      names abstracted    `CALL(f0, v0)`

Renaming is by order of first appearance WITHIN THE PATH, which is exactly an
order-preserving bijection -- so equality of `iso` is consistency-checked across
the whole path by construction, and comparing two operations later costs one
string equality instead of two regex substitutions.

WHAT IS DELIBERATELY BOUNDED, AND WHY IT IS SAID OUT LOUD

Symbolic execution of real code explodes. Every bound here is a named constant
with a stated cost, because the previous version had a cap that DID NOTHING --
`self.paths` never exceeded one element and `execute_stmts` never touched it, so
the only real limit was an undocumented `current_states[:50]`.

    MAX_PATHS     branches kept per function. Beyond this the earliest paths
                  survive, which biases toward the function's happy path.
    MAX_DEPTH     substitution depth. Without it a chain of assignments makes
                  each operand exponential in the length of the function, and
                  that -- not the number of candidates -- is what made the
                  cached scores 1.3 GB.
    MAX_SIG       characters per operand signature.

Nothing here is Python-specific by choice; it is Python-specific because it
reads `ast`. A second language needs its own front end producing the same `Op`
stream, and everything downstream is unchanged.
"""
from __future__ import annotations

import ast
from typing import Dict, List, Tuple

#: Branches kept per function. 64 covers every function in the ha_core and L2D
#: samples measured; the cap is hit by generated/table-driven code, where the
#: extra paths are near-duplicates anyway.
MAX_PATHS = 64

#: How deep an assignment chain is substituted before the operand is truncated
#: to `...`. 6 keeps `x = f(y); z = x + 1; return z` fully algebraic while
#: stopping a 40-statement function from producing megabyte-sized operands.
MAX_DEPTH = 6

#: Hard ceiling on one operand signature.
MAX_SIG = 400

#: Statement kinds. These ARE the alignment alphabet, so adding one changes the
#: feature vocabulary -- see align.FEATURE_KINDS.
KINDS = (
    "ASSIGN", "AUGASSIGN", "EXPR", "CALL", "RETURN", "YIELD", "RAISE",
    "ASSERT", "DELETE", "BRANCH_TRUE", "BRANCH_FALSE", "LOOP_BODY",
    "LOOP_EMPTY", "TRY", "EXCEPT", "FINALLY", "WITH", "MATCH_CASE",
    "BREAK", "CONTINUE", "IMPORT", "NESTED_DEF",
)

# Markers survive until canonicalisation, which is the only place that decides
# whether a name is kept or abstracted. Keeping them distinct means `strict`
# and `iso` come from ONE traversal instead of two.
_V = "\x01"        # a variable
_F = "\x02"        # a called function
_A = "\x03"        # an attribute
_C = "\x04"        # a constant, tagged with its type


class State:
    """Variable -> the expression that produced it. Copied per branch."""

    __slots__ = ("variables",)

    def __init__(self, variables=None):
        self.variables: Dict[str, str] = variables or {}

    def copy(self) -> "State":
        return State(dict(self.variables))


def _const_kind(v) -> str:
    if v is None:
        return "none"
    if isinstance(v, bool):          # BEFORE int -- bool IS an int in Python
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float"
    if isinstance(v, str):
        return "str"
    if isinstance(v, bytes):
        return "bytes"
    return type(v).__name__


class _Executor:
    """Walks one function body and yields (ops, state) per surviving path."""

    def __init__(self, max_paths=MAX_PATHS, max_depth=MAX_DEPTH):
        self.max_paths = max_paths
        self.max_depth = max_depth
        self.finished: List[List[Tuple[str, str]]] = []

    # -- expressions ------------------------------------------------------ #
    def ev(self, node, st: State, depth: int = 0) -> str:
        """One expression as an algebraic signature. Names carry markers so
        canonicalisation can decide later whether to keep or abstract them."""
        if depth > self.max_depth or node is None:
            return "..." if node is not None else f"{_C}none:None"
        r = self._ev(node, st, depth)
        return r if len(r) <= MAX_SIG else r[:MAX_SIG] + "~"

    def _ev(self, node, st, depth):
        d = depth + 1
        if isinstance(node, ast.Name):
            # THE SUBSTITUTION. This is the whole point: a name yields what it
            # was assigned, so the operand carries its derivation instead of
            # its spelling.
            known = st.variables.get(node.id)
            if known is not None:
                return known if depth < self.max_depth else "..."
            return f"{_V}{node.id}"
        if isinstance(node, ast.Constant):
            return f"{_C}{_const_kind(node.value)}:{node.value!r}"
        if isinstance(node, ast.Attribute):
            return f"ATTR({self.ev(node.value, st, d)},{_A}{node.attr})"
        if isinstance(node, ast.Subscript):
            return f"INDEX({self.ev(node.value, st, d)},{self.ev(node.slice, st, d)})"
        if isinstance(node, ast.BinOp):
            return (f"ARITH({type(node.op).__name__},"
                    f"{self.ev(node.left, st, d)},{self.ev(node.right, st, d)})")
        if isinstance(node, ast.UnaryOp):
            return f"UNARY({type(node.op).__name__},{self.ev(node.operand, st, d)})"
        if isinstance(node, ast.BoolOp):
            inner = ",".join(self.ev(v, st, d) for v in node.values)
            return f"BOOL({type(node.op).__name__},{inner})"
        if isinstance(node, ast.Compare):
            ops = "".join(type(o).__name__ for o in node.ops)
            inner = ",".join(self.ev(c, st, d) for c in node.comparators)
            return f"COMPARE({ops},{self.ev(node.left, st, d)},{inner})"
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name):
                head = f"{_F}{fn.id}"
            elif isinstance(fn, ast.Attribute):
                head = f"{self.ev(fn.value, st, d)}.{_F}{fn.attr}"
            else:
                head = self.ev(fn, st, d)
            args = ",".join(self.ev(a, st, d) for a in node.args)
            kw = ",".join(f"{k.arg}=" + self.ev(k.value, st, d)
                          for k in node.keywords if k.arg)
            return f"CALL({head},{args}{';' + kw if kw else ''})"
        if isinstance(node, ast.Await):
            return f"AWAIT({self.ev(node.value, st, d)})"
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return f"{type(node).__name__.upper()}({len(node.elts)})"
        if isinstance(node, ast.Dict):
            return f"DICT({len(node.keys)})"
        if isinstance(node, ast.JoinedStr):
            return "FSTRING"
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp,
                             ast.GeneratorExp)):
            return f"{type(node).__name__.upper()}"
        if isinstance(node, ast.IfExp):
            return (f"TERNARY({self.ev(node.test, st, d)},"
                    f"{self.ev(node.body, st, d)},{self.ev(node.orelse, st, d)})")
        if isinstance(node, ast.Starred):
            return f"STAR({self.ev(node.value, st, d)})"
        if isinstance(node, ast.Lambda):
            return "LAMBDA"
        if isinstance(node, ast.Slice):
            return "SLICE"
        return type(node).__name__.upper()

    # -- binding ---------------------------------------------------------- #
    def bind(self, target, val, st: State):
        """Record what a target now holds. Tuple targets bind every element to
        the same value: the algebra cannot say which element goes where, and
        claiming otherwise would be a false def-use edge."""
        if isinstance(target, ast.Name):
            st.variables[target.id] = val
        elif isinstance(target, ast.Attribute):
            st.variables[f"ATTR(?,{_A}{target.attr})"] = val
        elif isinstance(target, (ast.Tuple, ast.List)):
            for el in target.elts:
                self.bind(el, f"UNPACK({val})", st)

    # -- statements ------------------------------------------------------- #
    def run(self, body, live):
        """live: [(State, ops)] -> [(State, ops)] for paths still running.

        Paths that RETURN or RAISE leave `live` and land in `self.finished`;
        that is what makes a path a path rather than a prefix.
        """
        for stmt in body:
            if not live:
                break
            nxt = []
            for st, ops in live:
                nxt.extend(self.step(stmt, st, ops))
            live = nxt[:self.max_paths]
        return live

    def step(self, stmt, st, ops):
        ev, bind = self.ev, self.bind

        if isinstance(stmt, ast.Assign):
            val = ev(stmt.value, st)
            st = st.copy()
            for t in stmt.targets:
                bind(t, val, st)
            return [(st, ops + [("ASSIGN", val)])]

        if isinstance(stmt, ast.AugAssign):
            val = (f"ARITH({type(stmt.op).__name__},"
                   f"{ev(stmt.target, st)},{ev(stmt.value, st)})")
            st = st.copy()
            bind(stmt.target, val, st)
            return [(st, ops + [("AUGASSIGN", val)])]

        if isinstance(stmt, ast.AnnAssign):
            if stmt.value is None:
                return [(st, ops)]
            val = ev(stmt.value, st)
            st = st.copy()
            bind(stmt.target, val, st)
            return [(st, ops + [("ASSIGN", val)])]

        if isinstance(stmt, ast.Expr):
            val = ev(stmt.value, st)
            # A bare call is the commonest statement in the code this ranks;
            # giving it its own kind lets the tuner price it separately from
            # an attribute access evaluated for effect.
            kind = "CALL" if isinstance(stmt.value, (ast.Call, ast.Await)) else "EXPR"
            return [(st, ops + [(kind, val)])]

        if isinstance(stmt, ast.Return):
            self.finish(ops + [("RETURN", ev(stmt.value, st))])
            return []

        if isinstance(stmt, ast.Raise):
            self.finish(ops + [("RAISE", ev(stmt.exc, st) if stmt.exc else "bare")])
            return []

        if isinstance(stmt, (ast.Break, ast.Continue)):
            return [(st, ops + [(type(stmt).__name__.upper(), "")])]

        if isinstance(stmt, ast.Assert):
            return [(st, ops + [("ASSERT", ev(stmt.test, st))])]

        if isinstance(stmt, ast.Delete):
            return [(st, ops + [("DELETE", ",".join(ev(t, st) for t in stmt.targets))])]

        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            return [(st, ops + [("IMPORT", "")])]

        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            # A nested definition is not executed here. Recording that one
            # EXISTS is real structural evidence; walking into it would mix a
            # closure's paths into its parent's.
            return [(st, ops + [("NESTED_DEF", "")])]

        if isinstance(stmt, ast.If):
            cond = ev(stmt.test, st)
            out = self.run(stmt.body, [(st.copy(), ops + [("BRANCH_TRUE", cond)])])
            if stmt.orelse:
                out += self.run(stmt.orelse,
                                [(st.copy(), ops + [("BRANCH_FALSE", cond)])])
            else:
                out += [(st.copy(), ops + [("BRANCH_FALSE", cond)])]
            return out[:self.max_paths]

        if isinstance(stmt, (ast.For, ast.AsyncFor)):
            it = ev(stmt.iter, st)
            body_st = st.copy()
            self.bind(stmt.target, f"ITEM({it})", body_st)
            # One pass through the body, plus the zero-iteration path. Two
            # passes would double every loop for a shape already captured.
            out = self.run(stmt.body, [(body_st, ops + [("LOOP_BODY", it)])])
            out += self.run(stmt.orelse or [],
                            [(st.copy(), ops + [("LOOP_EMPTY", it)])])
            return out[:self.max_paths]

        if isinstance(stmt, ast.While):
            cond = ev(stmt.test, st)
            out = self.run(stmt.body, [(st.copy(), ops + [("LOOP_BODY", cond)])])
            out += self.run(stmt.orelse or [],
                            [(st.copy(), ops + [("LOOP_EMPTY", cond)])])
            return out[:self.max_paths]

        if isinstance(stmt, (ast.With, ast.AsyncWith)):
            names = ",".join(ev(i.context_expr, st) for i in stmt.items)
            st = st.copy()
            for i in stmt.items:
                if i.optional_vars is not None:
                    self.bind(i.optional_vars, f"ENTER({ev(i.context_expr, st)})", st)
            return self.run(stmt.body, [(st, ops + [("WITH", names)])])

        if isinstance(stmt, ast.Try) or type(stmt).__name__ == "TryStar":
            return self.try_(stmt, st, ops)

        if type(stmt).__name__ == "Match":
            subj = ev(stmt.subject, st)
            out = []
            for case in stmt.cases:
                out += self.run(case.body,
                                [(st.copy(), ops + [("MATCH_CASE", subj)])])
            return out[:self.max_paths] or [(st, ops)]

        return [(st, ops)]

    def try_(self, stmt, st, ops):
        """try/except/else/finally -- the construct the old executor dropped.

        Each handler is a real path: it is where the error branch of the code
        lives, and an error branch is exactly where the bugs this ranks tend to
        be. `finally` runs on every surviving path, so it is appended to each
        rather than forked.
        """
        out = []
        happy = self.run(stmt.body, [(st.copy(), ops + [("TRY", "")])])
        if stmt.orelse:
            happy = self.run(stmt.orelse, happy)
        out += happy
        for h in stmt.handlers:
            typ = self.ev(h.type, st) if h.type is not None else "bare"
            hst = st.copy()
            if getattr(h, "name", None):
                # CPython stores `except E as err` as a plain string field,
                # not a Name node -- bind it explicitly or `err` reads as free.
                hst.variables[h.name] = f"EXC({typ})"
            out += self.run(h.body, [(hst, ops + [("EXCEPT", typ)])])
        out = out[:self.max_paths]
        if stmt.finalbody:
            out = [p for s, o in out
                   for p in self.run(stmt.finalbody, [(s, o + [("FINALLY", "")])])]
        return out[:self.max_paths]

    def finish(self, ops):
        if len(self.finished) < self.max_paths:
            self.finished.append(ops)


# ------------------------------------------------------------------------- #
def shape_of(sig: str) -> str:
    """The operand's OUTERMOST form only -- constructor, plus the operator when
    the constructor has one.

    THIRD LEVEL, AND IT EXISTS FOR A MEASURED REASON. A model guessing at a
    function it cannot see writes flat operands: `COMPARE(GtE, v1, v2)`. Real
    code, after substitution, carries the derivation:
    `COMPARE(GtE, CALL(f0, ATTR(v0, a0)), ATTR(v0, a1))`. Those are never
    isomorphic, so the strongest structural evidence there is -- WHICH
    COMPARISON OPERATOR the branch uses, the exact thing that separates `>=`
    from `>` -- collapsed to `MATCH_KIND`, indistinguishable from "some
    comparison happens here".

    `shape` compares `COMPARE:GtE` against `COMPARE:GtE` and lets that count.
    It sits strictly between `iso` and `kind`, and gets its own weight so the
    tuner decides what it is worth.
    """
    if not sig:
        return ""
    i = sig.find("(")
    if i <= 0:
        return "VAL"
    head = sig[:i]
    if head in ("COMPARE", "ARITH", "BOOL", "UNARY"):
        j = sig.find(",", i)
        return f"{head}:{sig[i + 1:j]}" if j > 0 else head
    return head


def canonicalise(ops):
    """[(kind, raw)] -> [(kind, strict, iso, shape)], renaming ONCE per path.

    First appearance order gives an order-preserving bijection, so two paths
    have equal `iso` at an operation only if every name used up to that point
    corresponded consistently. That is what makes this isomorphism rather than
    the old per-operation regex, which could contradict itself between one
    operation and the next.
    """
    vmap, fmap, amap = {}, {}, {}
    out = []
    for kind, raw in ops:
        strict, iso, i, n = [], [], 0, len(raw)
        while i < n:
            ch = raw[i]
            if ch in (_V, _F, _A):
                j = i + 1
                while j < n and (raw[j].isalnum() or raw[j] == "_"):
                    j += 1
                name = raw[i + 1:j]
                strict.append(name)
                m, pre = ((vmap, "v") if ch == _V else
                          (fmap, "f") if ch == _F else (amap, "a"))
                if name not in m:
                    m[name] = f"{pre}{len(m)}"
                iso.append(m[name])
                i = j
            elif ch == _C:
                j = raw.find(":", i + 1)
                if j < 0:
                    j = n
                k = raw[i + 1:j]
                e = j + 1
                # The literal is repr()'d, so it cannot contain a raw marker;
                # stop at the next structural character.
                while e < n and raw[e] not in ",)":
                    e += 1
                strict.append(raw[j + 1:e])
                iso.append(f"C<{k}>")          # type, not value
                i = e
            else:
                strict.append(ch)
                iso.append(ch)
                i += 1
        # Clamp AFTER rewriting, not only before. Canonicalisation can grow a
        # signature -- a one-character variable becomes `v10` once a path has
        # eleven distinct names -- so a bound applied to the raw form only is
        # not a bound on what gets stored and compared.
        s, o = "".join(strict), "".join(iso)
        out.append((kind,
                    s if len(s) <= MAX_SIG else s[:MAX_SIG] + "~",
                    o if len(o) <= MAX_SIG else o[:MAX_SIG] + "~",
                    shape_of(o)))
    return out


def paths_of_source(src: str, name: str = None, max_paths: int = MAX_PATHS):
    """Source of ONE function (or a module containing it) -> [[(kind, strict, iso)]].

    `name` picks the function when the source holds several; without it the
    first top-level function is used. The old version returned on the first
    function found by `ast.walk`, which is document order and therefore picks a
    nested helper over its parent whenever the helper is written first.
    """
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    fn = None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if name is None or node.name == name:
                fn = node
                break
    if fn is None:
        # Bare statements with no `def` -- the shape an LLM often emits.
        ex = _Executor(max_paths=max_paths)
        live = ex.run(tree.body, [(State(), [])])
        for st, ops in live:
            ex.finish(ops)
        return [canonicalise(o) for o in ex.finished if o]
    return paths_of_function(fn, max_paths=max_paths)


def paths_of_function(fn, max_paths: int = MAX_PATHS):
    ex = _Executor(max_paths=max_paths)
    st = State()
    args = fn.args
    ordered = list(getattr(args, "posonlyargs", [])) + list(args.args)
    if args.vararg:
        ordered.append(args.vararg)
    ordered += list(args.kwonlyargs)
    if args.kwarg:
        ordered.append(args.kwarg)
    for a in ordered:
        # Parameters are free variables: they keep their marker so
        # canonicalisation numbers them in signature order, which is what makes
        # two functions with the same shape and different parameter names
        # isomorphic.
        st.variables[a.arg] = f"{_V}{a.arg}"
    live = ex.run(fn.body, [(st, [])])
    for _st, ops in live:
        ex.finish(ops + [("RETURN", f"{_C}none:None")])   # implicit fall-off
    return [canonicalise(o) for o in ex.finished if o]
