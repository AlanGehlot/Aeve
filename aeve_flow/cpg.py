"""
Hierarchical code graph for Python (single language, v1).

This is the structure you visualized: an OUTER graph of blocks (scopes: module,
functions, classes) — with lightweight control-flow between statements — and,
INSIDE each block, the NESTED tree of canonical nodes (the CPG part), plus the
VARIABLES that live in that scope.

    module                                   ← Block (scope)
      ├─ binary_search           (function)  ← child Block, its own scope
      │    nodes:  while@34/cond [low <= high]   ← canonical node, path-addressed
      │            if@37/cond    [val == query]
      │            call ...
      │    vars:   low (def 33), high (def 33), mid (def 35) ...
      │    cflow:  33→34 seq, 34→35 loop-body, ...
      └─ binary_search_recur     (function)

Why this shape:
  * Every node has a PATH (module/binary_search/while@34/cond) — a deterministic
    address, so an edit targets a node, not a fragile line number, and the big
    model can point at a target compactly ("binary_search's loop guard").
  * SCOPE nesting disambiguates: `low` in binary_search is a different node from
    `low` in binary_search_recur, so an expectation can be scoped to one function.
  * VARIABLES are first-class (def-site + uses), which is what later lets the
    overlap tell `user` from `admin` in a call — the binding class.

It is deliberately Python-only. Once the idea proves out, the same Block/Node
shape is produced from tree-sitter for other languages (that's the "merge an open
library" step) — the overlap and the editor never change, because they consume
this structure, not the parser.

`flatten()` yields the canonical `Construct`s (from canon.py) with `path`/`scope`
filled in, so the existing overlap engine works unchanged.
"""
from __future__ import annotations

import ast
import threading
from dataclasses import dataclass, field
from typing import Dict, List, Optional

#: per-thread pre-split source lines for the CPG build in progress (see _seg).
_TLS = threading.local()

from .canon import Construct, BRANCH, COMPARE, CALL, ASSIGN, RETURN, EMPTY_FLOW

_PY_CMP = {
    ast.Eq: "==", ast.NotEq: "!=", ast.Lt: "<", ast.LtE: "<=",
    ast.Gt: ">", ast.GtE: ">=", ast.Is: "is", ast.IsNot: "is not",
    ast.In: "in", ast.NotIn: "not in",
}
_SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
# statement types whose bodies we descend into WITHIN a scope (not new scopes)
_BODY_FIELDS = ("body", "orelse", "finalbody")


@dataclass
class VarNode:
    name: str
    def_line: int
    scope: str
    uses: List[int] = field(default_factory=list)


@dataclass
class CFEdge:
    src_line: int
    dst_line: int
    kind: str          # seq | true | false | loop


@dataclass
class Block:
    """A scope: module, function, or class."""
    name: str
    kind: str                                  # module | function | class
    path: str
    line: int = 0
    parent: Optional[str] = None
    children: List["Block"] = field(default_factory=list)
    nodes: List[Construct] = field(default_factory=list)
    variables: Dict[str, VarNode] = field(default_factory=dict)
    cflow: List[CFEdge] = field(default_factory=list)

    # -- traversal helpers --
    def walk(self) -> List["Block"]:
        out = [self]
        for c in self.children:
            out.extend(c.walk())
        return out

    def flatten(self) -> List[Construct]:
        out = list(self.nodes)
        for c in self.children:
            out.extend(c.flatten())
        return out

    def find_by_path(self, path: str) -> Optional[Construct]:
        for n in self.flatten():
            if n.path == path:
                return n
        return None


# =========================================================================
# Build
# =========================================================================
def build_cpg(source: str) -> Block:
    tree = ast.parse(source)
    root = Block(name="module", kind="module", path="module")
    # Pre-split the source ONCE (thread-local) so every _seg() slice is O(segment)
    # instead of re-splitting the whole file per node (the old O(n^2) hot path).
    prev = getattr(_TLS, "lines", None)
    _TLS.lines = _split_source(source)
    try:
        _fill_scope(tree, root, source)
        _resolve_data_flow(root)
    finally:
        _TLS.lines = prev          # restore (supports nested/reentrant builds)
    return root

def _resolve_data_flow(block: Block):
    # O(n): extend an immutable FlowMap (O(1), structural sharing) instead of
    # copying the whole var dict at every node (which was O(n^2) per scope --
    # a 120 KB module spent ~22 s here alone).
    nodes = sorted(block.nodes, key=lambda n: getattr(n, "byte_start", n.line))
    flow = EMPTY_FLOW
    for n in nodes:
        if n.kind == "assign" and n.target:
            flow = flow.set(n.target, n.value)
        n.flows_from = flow

    for child in block.children:
        _resolve_data_flow(child)


def _fill_scope(scope_ast, block: Block, source: str) -> None:
    """Populate `block` with the nodes/vars/children of `scope_ast`'s body,
    descending through control flow but NOT into nested defs (those become
    child blocks)."""
    body = list(getattr(scope_ast, "body", []))
    # class/function params → variable defs
    if isinstance(scope_ast, (ast.FunctionDef, ast.AsyncFunctionDef)):
        for a in scope_ast.args.args + scope_ast.args.posonlyargs + scope_ast.args.kwonlyargs:
            block.variables.setdefault(a.arg, VarNode(a.arg, scope_ast.lineno, block.path))
    _walk_stmts(body, block, source)
    _compute_cflow(body, block)


def _walk_stmts(stmts, block: Block, source: str) -> None:
    for st in stmts:
        if isinstance(st, _SCOPE_NODES):
            child = Block(name=st.name, kind=("class" if isinstance(st, ast.ClassDef)
                                              else "function"),
                          path=f"{block.path}/{st.name}", line=st.lineno,
                          parent=block.path)
            block.children.append(child)
            _fill_scope(st, child, source)
            continue
        _emit_stmt(st, block, source)
        # descend into control-flow bodies (same scope)
        for fld in _BODY_FIELDS:
            sub = getattr(st, fld, None)
            if isinstance(sub, list):
                _walk_stmts(sub, block, source)


def _emit_stmt(st, block: Block, source: str) -> None:
    S = block.path
    # ---- structural conditions get a role-tagged path ----
    if isinstance(st, ast.If) and isinstance(st.test, ast.Compare):
        block.nodes.append(_compare_construct(st.test, source, BRANCH,
                                               f"{S}/if@{st.lineno}/cond", S))
    elif isinstance(st, ast.While) and isinstance(st.test, ast.Compare):
        block.nodes.append(_compare_construct(st.test, source, COMPARE,
                                               f"{S}/while@{st.lineno}/cond", S))
    elif isinstance(st, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
        block.nodes.append(_assign_construct(st, source, S))
        for name, line in _assigned_names(st):
            block.variables.setdefault(name, VarNode(name, line, S))
    elif isinstance(st, ast.Return) and st.value is not None:
        block.nodes.append(_span_construct(RETURN, st.value, source, S,
                                           f"{S}/return@{st.lineno}",
                                           value=_seg(st.value, source)))
    elif isinstance(st, ast.For):
        for name, line in _for_targets(st):
            block.variables.setdefault(name, VarNode(name, line, S))

    # ---- calls / standalone compares in THIS statement's OWN expressions ----
    # (only st's expression parts, never its nested statement bodies — those are
    #  visited by _walk_stmts, so descending here would double-emit them)
    for sub in _own_exprs(st):
        if isinstance(sub, ast.Call):
            block.nodes.append(_call_construct(sub, source, S))
        elif isinstance(sub, ast.Compare) and not _is_handled_cond(st, sub):
            block.nodes.append(_compare_construct(
                sub, source, COMPARE, f"{S}/compare@{getattr(sub,'lineno',0)}", S))
        elif isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
            v = block.variables.get(sub.id)
            if v is not None:
                v.uses.append(getattr(sub, "lineno", 0))


#: statement fields that hold NESTED statements — never descended into for the
#: expression sub-scan (they are visited as statements by _walk_stmts)
_STMT_LIST_FIELDS = {"body", "orelse", "finalbody", "handlers"}


def _own_exprs(st):
    """Yield every expression node belonging to `st` itself — walking its
    expression fields (test, value, targets, iter, ...) but stopping at any
    nested statement, so nested blocks are not re-processed here."""
    for fld, value in ast.iter_fields(st):
        if fld in _STMT_LIST_FIELDS:
            continue
        items = value if isinstance(value, list) else [value]
        for item in items:
            if isinstance(item, ast.AST) and not isinstance(item, ast.stmt):
                for n in ast.walk(item):
                    if not isinstance(n, ast.stmt):
                        yield n


def _is_handled_cond(st, cmp) -> bool:
    return isinstance(st, (ast.If, ast.While)) and getattr(st, "test", None) is cmp


# ---- construct builders (carry precise spans + verbatim text) ----
def _compare_parts(cmp: ast.Compare):
    if len(cmp.ops) != 1:
        return None
    op = _PY_CMP.get(type(cmp.ops[0]))
    if op is None:
        return None
    return op, ast.unparse(cmp.left), ast.unparse(cmp.comparators[0])


def _compare_construct(cmp, source, kind, path, scope) -> Construct:
    parts = _compare_parts(cmp)
    op, left, right = parts if parts else (None, ast.unparse(cmp), None)
    c = _span_construct(kind, cmp, source, scope, path, op=op, left=left, right=right)
    return c


def _call_construct(call, source, scope) -> Construct:
    callee = ast.unparse(call.func)
    path = f"{scope}/call:{callee}@{getattr(call,'lineno',0)}"
    return _span_construct(CALL, call, source, scope, path,
                           callee=callee, args=[ast.unparse(a) for a in call.args])


def _assign_construct(st, source, scope) -> Construct:
    if isinstance(st, ast.AugAssign):
        target, value = ast.unparse(st.target), ast.unparse(st.value)
    elif isinstance(st, ast.AnnAssign):
        target = ast.unparse(st.target)
        value = ast.unparse(st.value) if st.value is not None else None
    else:
        target = ", ".join(ast.unparse(t) for t in st.targets)
        value = ast.unparse(st.value)
    return _span_construct(ASSIGN, st, source, scope,
                           f"{scope}/assign@{st.lineno}", target=target, value=value)


def _span_construct(kind, ast_node, source, scope, path, **kw) -> Construct:
    seg = _seg(ast_node, source)
    return Construct(
        kind=kind, line=getattr(ast_node, "lineno", 0),
        col=getattr(ast_node, "col_offset", 0),
        end_line=getattr(ast_node, "end_lineno", 0),
        end_col=getattr(ast_node, "end_col_offset", 0),
        lang="python", raw=seg or "", path=path, scope=scope, **kw)


def _split_source(source: str):
    """Line list matching AST lineno semantics (universal newlines, keepends,
    NOT splitting on form-feed) -- computed ONCE per file, not per node."""
    f = getattr(ast, "_splitlines_no_ff", None)
    if f is not None:
        return f(source)
    return source.splitlines(keepends=True)


def _seg_from_lines(lines, node) -> str:
    """`ast.get_source_segment` (padded=False) but reusing a PRE-SPLIT line list
    instead of re-splitting the whole source on every call. col offsets are
    UTF-8 byte offsets into their line, exactly as CPython computes them, so
    non-ASCII source stays correct."""
    end_lineno = getattr(node, "end_lineno", None)
    end_col = getattr(node, "end_col_offset", None)
    if end_lineno is None or end_col is None:
        return ""
    lineno = node.lineno - 1
    end_lineno -= 1
    col = node.col_offset
    if lineno < 0 or end_lineno >= len(lines):
        return ""
    if end_lineno == lineno:
        return lines[lineno].encode()[col:end_col].decode()
    first = lines[lineno].encode()[col:].decode()
    last = lines[end_lineno].encode()[:end_col].decode()
    return first + "".join(lines[lineno + 1:end_lineno]) + last


def _seg(node, source: str) -> str:
    # Use the per-build pre-split line list when available (O(1) amortised);
    # only fall back to the O(source) re-split if a caller reached here without
    # one (e.g. build_cpg used on a bare node).
    lines = getattr(_TLS, "lines", None)
    try:
        if lines is not None:
            return _seg_from_lines(lines, node)
        return ast.get_source_segment(source, node) or ""
    except Exception:
        return ""


# ---- variable helpers ----
def _assigned_names(st):
    out = []
    if isinstance(st, ast.AugAssign) and isinstance(st.target, ast.Name):
        out.append((st.target.id, st.lineno))
    elif isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name):
        out.append((st.target.id, st.lineno))
    elif isinstance(st, ast.Assign):
        for t in st.targets:
            for n in ast.walk(t):
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                    out.append((n.id, st.lineno))
    return out


def _for_targets(st):
    return [(n.id, st.lineno) for n in ast.walk(st.target)
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)]


# ---- lightweight statement-level control flow (v1, for completeness) ----
def _compute_cflow(body, block: Block) -> None:
    prev = None
    for st in body:
        ln = getattr(st, "lineno", 0)
        if prev is not None:
            block.cflow.append(CFEdge(prev, ln, "seq"))
        if isinstance(st, ast.If):
            if st.body:
                block.cflow.append(CFEdge(ln, st.body[0].lineno, "true"))
            if st.orelse:
                block.cflow.append(CFEdge(ln, st.orelse[0].lineno, "false"))
        elif isinstance(st, (ast.While, ast.For)) and st.body:
            block.cflow.append(CFEdge(ln, st.body[0].lineno, "loop"))
        prev = st


# =========================================================================
# Text projection — what the big model / the small model is shown
# =========================================================================
def outline(block: Block, indent: int = 0) -> str:
    pad = "  " * indent
    lines = [f"{pad}{block.kind} {block.name}   [{block.path}]"]
    if block.variables:
        vs = ", ".join(f"{v.name}(def L{v.def_line})" for v in block.variables.values())
        lines.append(f"{pad}  vars: {vs}")
    for n in block.nodes:
        lines.append(f"{pad}  · {n.path}   →   {n.raw}")
    for c in block.children:
        lines.append(outline(c, indent + 1))
    return "\n".join(lines)
