"""
drift_guard — decide whether an upstream change (THEIRS) *interferes* with our
pending edit (OURS), by the code's dependency interlinking rather than by lines.

The question this answers is the one from the drift discussion: when a file we
were about to write moved underneath us, don't just ask "did they touch the same
lines" — ask "did they touch anything our change is INTERLINKED with?"  A callee
whose signature we depend on, a module global we read, a caller of ours, or a
brand-new edge into our code that wasn't there before.

Given three versions:
    BASE    the common ancestor we branched our edit from
    OURS    BASE + our edit
    THEIRS  BASE + the drift that landed on disk

it returns a Verdict:
    SAFE        the drift is outside our change's dependency neighbourhood
                -> splice our edit in deterministically, no LLM
    INTERFERES  the drift lands inside it (or changes a callee's signature, or
                adds/removes a link into our symbols) -> hand OURS+THEIRS to the
                LLM to merge, or ask the human

Bias: anything we cannot resolve (a parse error, a dynamic access we can't follow)
returns INTERFERES. A needless LLM merge costs one cheap call; a missed conflict
costs a silent bug. So recall on INTERFERES matters more than precision.

Scope: this is a Python-`ast` prototype. Aeve's own SymbolTable is tree-sitter
(multi-language) and needs grammar files this sandbox lacks, so this proves the
idea on Python only. The graph it builds — symbol -> refs, callers/callees,
shared globals — is the same shape aeve_graph exposes, so the classifier logic
ports; only the parser swaps.
"""
from __future__ import annotations

import ast
import copy
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple


# --------------------------------------------------------------------------- #
# the reference graph
# --------------------------------------------------------------------------- #

@dataclass
class Symbol:
    key: str                      # "func" or "Class.method" or "Class"
    kind: str                     # function | method | class
    args: Tuple[str, ...]         # parameter names (signature)
    body_hash: int                # structural hash, ignores comments/formatting
    refs: Set[str] = field(default_factory=set)          # names it calls / loads
    reads: Set[str] = field(default_factory=set)         # module globals it reads
    writes: Set[str] = field(default_factory=set)        # module globals it writes
    field_reads: Set[str] = field(default_factory=set)   # self.<attr> it reads ("Class#attr")
    field_writes: Set[str] = field(default_factory=set)  # self.<attr> it writes
    dynamic: bool = False                                # dispatches via getattr/eval/…

    @property
    def state_reads(self) -> Set[str]:
        return self.reads | self.field_reads

    @property
    def state_writes(self) -> Set[str]:
        return self.writes | self.field_writes


# calls whose target a static reader cannot follow — their presence near our
# change means the call graph is untrustworthy, so we escalate rather than guess
DYNAMIC_BUILTINS = {"getattr", "setattr", "eval", "exec", "__import__",
                    "globals", "locals", "vars", "compile"}


class _RefCollector(ast.NodeVisitor):
    """Names a function body references: call targets, attribute names, loads."""

    def __init__(self, local_names: Set[str]):
        self.local = local_names
        self.refs: Set[str] = set()
        self.dynamic = False              # uses getattr/eval/... to dispatch

    def visit_Call(self, node: ast.Call):
        f = node.func
        if isinstance(f, ast.Name):
            self.refs.add(f.id)
            if f.id in DYNAMIC_BUILTINS:
                self.dynamic = True
        elif isinstance(f, ast.Attribute):
            self.refs.add(f.attr)
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute):
        self.refs.add(node.attr)
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name):
        if isinstance(node.ctx, ast.Load) and node.id not in self.local:
            self.refs.add(node.id)
        self.generic_visit(node)


def _func_locals(node) -> Set[str]:
    """Params + names bound inside the function (so a local isn't read as global)."""
    local: Set[str] = set()
    a = node.args
    for group in (a.posonlyargs, a.args, a.kwonlyargs):
        local.update(arg.arg for arg in group)
    if a.vararg:
        local.add(a.vararg.arg)
    if a.kwarg:
        local.add(a.kwarg.arg)
    for n in ast.walk(node):
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name):
                    local.add(t.id)
        elif isinstance(n, (ast.For, ast.comprehension)) and isinstance(
                getattr(n, "target", None), ast.Name):
            local.add(n.target.id)
    return local


def _globals_declared(node) -> Set[str]:
    return {name for n in ast.walk(node) if isinstance(n, ast.Global)
            for name in n.names}


def _self_fields(node, self_name: str, owner: str) -> Tuple[Set[str], Set[str]]:
    """(reads, writes) of `self.<attr>`, namespaced by class. This is the shared-
    mutable-state coupling ('ammo sets a flag, health reads it') the call graph
    is blind to. Split by read/write so the linker can require a WRITER — two
    methods that both only READ the same field do not affect each other."""
    reads: Set[str] = set()
    writes: Set[str] = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) \
                and n.value.id == self_name:
            tok = f"{owner}#{n.attr}"
            (writes if isinstance(n.ctx, ast.Store) else reads).add(tok)
    return reads, writes


def _make_symbol(node, key: str, kind: str, module_globals: Set[str],
                 owner: Optional[str] = None,
                 self_name: Optional[str] = None) -> Symbol:
    local = _func_locals(node) if isinstance(
        node, (ast.FunctionDef, ast.AsyncFunctionDef)) else set()
    rc = _RefCollector(local)
    # only walk the direct body, not nested def signatures' defaults twice
    for stmt in getattr(node, "body", []):
        rc.visit(stmt)
    args: Tuple[str, ...] = ()
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        a = node.args
        args = tuple(arg.arg for group in (a.posonlyargs, a.args, a.kwonlyargs)
                     for arg in group)
    declared = _globals_declared(node)
    reads = (rc.refs & module_globals) - declared
    writes = declared & module_globals
    freads, fwrites = (_self_fields(node, self_name, owner)
                       if (owner and self_name) else (set(), set()))
    body_hash = hash(ast.dump(node, annotate_fields=False))
    return Symbol(key=key, kind=kind, args=args, body_hash=body_hash,
                  refs=rc.refs, reads=reads,
                  writes=writes | (declared & module_globals),
                  field_reads=freads, field_writes=fwrites, dynamic=rc.dynamic)


def module_symbols(src: str) -> Optional[Dict[str, Symbol]]:
    """Parse a module into {key: Symbol}. None on a syntax error (caller escalates)."""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return None

    module_globals: Set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            module_globals.add(node.name)
        elif isinstance(node, ast.Assign):
            module_globals.update(t.id for t in node.targets
                                  if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            module_globals.add(node.target.id)

    symbols: Dict[str, Symbol] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            symbols[node.name] = _make_symbol(node, node.name, "function",
                                              module_globals)
        elif isinstance(node, ast.ClassDef):
            # class SHELL only: class-level statements, not the method bodies.
            # Hashing the methods into the class meant editing ONE method marked
            # the whole class changed — and since every method has the class in
            # its neighbourhood, every sibling method then looked interlinked.
            # That single mistake produced most of the real-repo false positives.
            shell = copy.copy(node)
            shell.body = [s for s in node.body
                          if not isinstance(s, (ast.FunctionDef,
                                                ast.AsyncFunctionDef))] or [ast.Pass()]
            symbols[node.name] = _make_symbol(shell, node.name, "class",
                                              module_globals)
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    key = f"{node.name}.{sub.name}"
                    pos = sub.args.posonlyargs + sub.args.args
                    self_name = pos[0].arg if pos else None
                    symbols[key] = _make_symbol(sub, key, "method",
                                                module_globals,
                                                owner=node.name, self_name=self_name)
    return symbols


# --------------------------------------------------------------------------- #
# diffing and neighbourhoods
# --------------------------------------------------------------------------- #

def changed_symbols(base: Dict[str, Symbol],
                    other: Dict[str, Symbol]) -> Set[str]:
    """Symbols added, removed, re-signatured, or with a changed body."""
    changed: Set[str] = set()
    for key in set(base) | set(other):
        b, o = base.get(key), other.get(key)
        if b is None or o is None:
            changed.add(key)                     # added or removed
        elif b.body_hash != o.body_hash or b.args != o.args:
            changed.add(key)                     # rewritten or re-signatured
    return changed


def _span(node) -> Tuple[int, int]:
    start = node.lineno
    for d in getattr(node, "decorator_list", []) or []:
        start = min(start, d.lineno)
    return start, getattr(node, "end_lineno", node.lineno)


def symbols_for_lines(src: str, changed_lines: Set[int]) -> Set[str]:
    """
    Which symbols a set of CHANGED LINE NUMBERS fall in.

    This is the answer to "don't diff the whole file — grab the areas the change
    touched." A git diff already hands you the changed line ranges per file, for
    free; this maps those lines to the enclosing function/method/class-shell, so
    `theirs_changed` comes straight from the hunks instead of a full symbol diff.
    At repo scale you call this only on the files git reports changed, and never
    parse the untouched ones at all.

    (A single parse is still needed to know where symbols begin and end — you
    can't find "the function a line lives in" without the function boundaries —
    but that is one cheap parse of one changed file, not a whole-repo scan.)
    """
    changed = set(changed_lines)
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return set()
    touched: Set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            s, e = _span(node)
            if any(s <= ln <= e for ln in changed):
                touched.add(node.name)
        elif isinstance(node, ast.ClassDef):
            method_lines: Set[int] = set()
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    s, e = _span(sub)
                    method_lines |= set(range(s, e + 1))
                    if any(s <= ln <= e for ln in changed):
                        touched.add(f"{node.name}.{sub.name}")
            cs, ce = _span(node)
            shell = set(range(cs, ce + 1)) - method_lines
            if shell & changed:                      # class-level line changed
                touched.add(node.name)
    return touched


def _simple_names(symbols: Dict[str, Symbol]) -> Dict[str, Set[str]]:
    """Map a bare name -> the symbol keys that define it (for call resolution)."""
    out: Dict[str, Set[str]] = {}
    for key in symbols:
        bare = key.split(".")[-1]
        out.setdefault(bare, set()).add(key)
    return out


def _expand_once(symbols: Dict[str, Symbol], by_name: Dict[str, Set[str]],
                 frontier: Set[str]) -> Set[str]:
    """One hop out from `frontier`: its callees, its callers, and everyone
    coupled through shared state where AT LEAST ONE SIDE WRITES it (a read-read
    share is not interference, so it is not a link)."""
    out: Set[str] = set()
    frontier_bares = {k.split(".")[-1] for k in frontier}

    fr_reads: Set[str] = set()
    fr_writes: Set[str] = set()
    for key in frontier:
        s = symbols.get(key)
        if not s:
            continue
        for ref in s.refs:                      # callees
            out |= by_name.get(ref, set())
        fr_reads |= s.state_reads
        fr_writes |= s.state_writes

    for key, s in symbols.items():
        if s.refs & frontier_bares:             # callers
            out.add(key)
            continue
        # state coupling, but only across a write: they write what we touch, or
        # we write what they touch
        if (s.state_writes & (fr_reads | fr_writes)) or (s.state_reads & fr_writes):
            out.add(key)
    return out


def neighbourhood(symbols: Dict[str, Symbol], focus: Set[str],
                  depth: int = 1) -> Set[str]:
    """
    Everything interlinked with `focus`:
      + callees / callers            (the call graph)
      + shared module globals        ("changing our calculations")
      + shared self.<field> state    (the ammo-sets-a-flag / health-reads-it
                                       coupling that call-graph analysis misses)

    `depth` follows the chain: depth=1 is the immediate neighbours; depth=2 also
    pulls in *their* neighbours (a coupling two hops away — ammo -> shared state
    -> combat -> health). Deeper catches more real couplings but, on tightly
    interlinked code, widens toward "everything is related," so the escalation
    that follows is meant to be filtered by the LLM, not trusted as precise.
    """
    by_name = _simple_names(symbols)
    nb: Set[str] = set(focus)
    frontier = set(focus)
    for _ in range(max(1, depth)):
        new = _expand_once(symbols, by_name, frontier) - nb
        if not new:
            break
        nb |= new
        frontier = new
    return nb


def _callees(symbols: Dict[str, Symbol], focus: Set[str]) -> Set[str]:
    by_name = _simple_names(symbols)
    out: Set[str] = set()
    for key in focus:
        s = symbols.get(key)
        if s:
            for ref in s.refs:
                out |= by_name.get(ref, set())
    return out - focus


def _callers_of(symbols: Dict[str, Symbol], targets: Set[str]) -> Set[str]:
    bares = {k.split(".")[-1] for k in targets}
    return {key for key, s in symbols.items() if s.refs & bares}


# --------------------------------------------------------------------------- #
# the verdict
# --------------------------------------------------------------------------- #

@dataclass
class Verdict:
    interferes: bool
    reasons: List[str] = field(default_factory=list)
    hits: Set[str] = field(default_factory=set)      # interfering symbols

    def __bool__(self):                               # truthy == interferes
        return self.interferes


def assess(base_src: str, ours_src: str, theirs_src: str,
           depth: int = 1) -> Verdict:
    """Does THEIRS interfere with OURS, given their common ancestor BASE?

    `depth` is how far the 'related' web is followed out from our edit (see
    neighbourhood): 1 = direct neighbours, higher = transitive coupling."""
    base = module_symbols(base_src)
    ours = module_symbols(ours_src)
    theirs = module_symbols(theirs_src)
    if base is None or ours is None or theirs is None:
        return Verdict(True, ["a version did not parse — escalate"], set())

    ours_changed = changed_symbols(base, ours)
    theirs_changed = changed_symbols(base, theirs)
    if not ours_changed:
        return Verdict(False, ["our edit changed no symbol"], set())
    if not theirs_changed:
        return Verdict(False, ["the drift changed no symbol"], set())

    nb = neighbourhood(ours, ours_changed, depth=depth)
    reasons: List[str] = []
    hits: Set[str] = set()

    # 0. dynamic dispatch in the CHANGED code (either side) -> the static call
    #    graph may be missing an edge from their edit to ours (a getattr()-
    #    dispatched call is invisible), so escalate rather than risk a FALSE
    #    NEGATIVE. Scoped to what actually changed, NOT the whole neighbourhood:
    #    escalating because some untouched neighbour happens to use getattr made
    #    getattr-heavy modules escalate on every unrelated drift.
    def _dyn(k: str) -> bool:
        s = ours.get(k) or theirs.get(k)
        return bool(s and s.dynamic)
    dyn = sorted(k for k in (ours_changed | theirs_changed) if _dyn(k))
    if dyn:
        return Verdict(True, [f"dynamic dispatch in the changed code ({dyn}); "
                              "static call graph unreliable — escalate"], set(dyn))

    # 1. drift landed inside our change's dependency neighbourhood
    overlap = theirs_changed & nb
    if overlap:
        hits |= overlap
        reasons.append(f"drift touched interlinked symbol(s): {sorted(overlap)}")

    # 2. a function we call had its SIGNATURE changed under us ("our calculations")
    for callee in _callees(ours, ours_changed):
        b, t = base.get(callee), theirs.get(callee)
        if b is not None and t is not None and b.args != t.args:
            hits.add(callee)
            reasons.append(f"callee '{callee}' signature changed: "
                           f"{b.args} -> {t.args}")
        elif b is not None and t is None:
            hits.add(callee)
            reasons.append(f"callee '{callee}' was removed by the drift")

    # 3. an edge INTO our code appeared or vanished ("interlinked that wasn't before")
    stable_focus = {k for k in ours_changed if k in base}
    if stable_focus:
        base_callers = _callers_of(base, stable_focus)
        theirs_callers = _callers_of(theirs, stable_focus)
        delta = (base_callers ^ theirs_callers)
        # only count callers the drift actually changed (not our own edit's echo)
        delta &= theirs_changed
        if delta:
            hits |= delta
            reasons.append(f"caller edge into our code changed: {sorted(delta)}")

    return Verdict(bool(hits), reasons or ["disjoint — safe to splice"], hits)
