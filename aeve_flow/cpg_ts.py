"""
Generic tree-sitter frontend — ONE extractor, every language, driven by data.

Instead of a hand-written frontend per language (the thing we were told to avoid),
this rides tree-sitter and a custom mapping file (lang_map.json): the mapping
says which NODE TYPES mean function / if / loop / compare / call / return / assign
for each language, and the extractor is generic. Field access
(condition/left/right/operator/function/arguments) is handled generically with
fallbacks, since those names are consistent across most grammars. Adding a
language is an entry in lang_map.json — data, not code.

Spans are byte-precise (tree-sitter byte offsets), so edits are correct on
non-ASCII source too — fixing the char-offset bug the hand-written C frontend had.

`build_graph_safe` never raises and reports coverage, so the caller can FALL
BACK to the normal agent when the graph can't handle a file (parse errors,
nothing extracted). The graph only ever speeds a task up; it never gates one.
"""
from __future__ import annotations

import json
import os
from typing import Optional, Tuple

from .canon import Construct, BRANCH, COMPARE, CALL, ASSIGN, RETURN, EMPTY_FLOW
from .cpg import Block

_HERE = os.path.dirname(os.path.abspath(__file__))
_MAP_PATH = os.path.join(_HERE, "lang_map.json")


import functools

def _get_map():
    if not os.path.exists(_MAP_PATH):
        return {}
    mtime = os.path.getmtime(_MAP_PATH)
    return _load_map(mtime)

@functools.lru_cache(maxsize=1)
def _load_map(mtime):
    with open(_MAP_PATH, encoding="utf-8") as f:
        return json.load(f)

def _get_cmp_ops():
    return set(_get_map().get("_comparison_ops", ["==", "!=", "<", "<=", ">", ">="]))

def reload_map():
    pass # No-op, mtime cache handles this automatically now

def _cfg(lang: str) -> dict:
    return _get_map().get("languages", {}).get(lang, {})

def supported_languages():
    return sorted(_get_map().get("languages", {}).keys())


# ---- helpers -------------------------------------------------------------
def _txt(node, src: bytes) -> str:
    if node is None: return ""
    return src[node.start_byte:node.end_byte].decode("utf-8", "replace")


def _descend(node, max_depth=5, _d=0):
    if node is None: return
    if _d > max_depth:
        return
    for c in node.children:
        yield c
        yield from _descend(c, max_depth, _d + 1)


def _first_ident(node, src, kinds=("identifier", "field_identifier", "type_identifier", "name")):
    for x in _descend(node, 3):
        if x.type in kinds or "ident" in x.type or "name" in x.type:
            return _txt(x, src)
    return None


def _mk(kind, node, src, scope, path, **kw) -> Construct:
    return Construct(
        kind=kind, line=node.start_point[0] + 1, col=node.start_point[1],
        end_line=node.end_point[0] + 1, end_col=node.end_point[1],
        byte_start=node.start_byte, byte_end=node.end_byte,
        raw=_txt(node, src), path=path, scope=scope, **kw)


def _compare_of(node, src):
    """(op, left, right) for a comparison node, handling both the field style
    (binary_expression: left/operator/right) and the token style
    (python comparison_operator: operands + an operator token child)."""
    cmp_ops = _get_cmp_ops()
    op = node.child_by_field_name("operator")
    left = node.child_by_field_name("left")
    right = node.child_by_field_name("right")
    if op is not None and left is not None and right is not None and _txt(op, src) in cmp_ops:
        return _txt(op, src), _txt(left, src), _txt(right, src)
    op_tok = next((c for c in node.children if _txt(c, src) in cmp_ops), None)
    if op_tok is not None:
        named = node.named_children
        if len(named) >= 2:
            return _txt(op_tok, src), _txt(named[0], src), _txt(named[-1], src)
    
    # Heuristic fallback: if it has exactly 3 named children and middle is punctuation
    if len(node.named_children) == 2 and len(node.children) == 3:
        if not node.children[1].is_named:
            return _txt(node.children[1], src), _txt(node.children[0], src), _txt(node.children[2], src)
    return None


def _cond_compare(stmt, src, cfg):
    # Try exact field name first
    c = stmt.child_by_field_name("condition")
    def is_cmp(t_name):
        return t_name in cfg.get("compare", []) or "binary" in t_name or "comparison" in t_name

    if c is not None:
        if is_cmp(c.type):
            r = _compare_of(c, src)
            if r: return c, r
        for d in _descend(c, 3):
            if is_cmp(d.type):
                r = _compare_of(d, src)
                if r: return d, r
                
    # DYNAMIC FALLBACK FOR 80+ LANGUAGES:
    # If the AST doesn't have a "condition" field, we scan the named children.
    # The condition is typically the first or second named child that is NOT a block.
    for child in stmt.named_children:
        # Stop if we hit the body block so we don't accidentally grab a comparison inside the loop/if body
        if "block" in child.type or "compound" in child.type or "body" in child.type or "statement" in child.type:
            continue
            
        if is_cmp(child.type):
            r = _compare_of(child, src)
            if r: return child, r
            
        for d in _descend(child, 3):
            if is_cmp(d.type):
                r = _compare_of(d, src)
                if r: return d, r
                
    return None


def _fn_name(node, src):
    n = node.child_by_field_name("name") or node.child_by_field_name("declarator")
    if n is not None:
        if n.type == "identifier" or "ident" in n.type or "name" in n.type:
            return _txt(n, src)
        # handle C/C++ function declarators
        if "declarator" in n.type:
            return _txt(n.child_by_field_name("declarator") or n, src)
    return _first_ident(node, src) or "<anon>"


def _fn_body(node):
    b = node.child_by_field_name("body")
    if b is not None:
        return b
    for c in reversed(node.children):
        if "block" in c.type or "compound" in c.type or "body" in c.type:
            return c
    return None


# ---- walk ----------------------------------------------------------------
def _walk(node, block, src, cfg, handled, stats):
    for child in node.children:
        stats["nodes"] += 1
        if child.type == "ERROR" or child.is_missing:
            stats["errors"] += 1
            
        t = child.type
        is_func = t in cfg.get("function", []) or "function" in t or "method" in t or "func" in t or "defn" in t or "def" == t or t in ("value_binding", "let_declaration")
        
        if is_func:
            name = _fn_name(child, src)
            cb = Block(name=name, kind="function", path=f"{block.path}/{name}",
                       line=child.start_point[0] + 1, parent=block.path)
            block.children.append(cb)
            body = _fn_body(child)
            if body is not None:
                _walk(body, cb, src, cfg, handled, stats)
            continue
            
        _emit(child, block, src, cfg, handled, stats)
        _walk(child, block, src, cfg, handled, stats)


def _emit(node, block, src, cfg, handled, stats):
    S, t = block.path, node.type
    
    is_if = t in cfg.get("if", []) or ("if" in t and ("statement" in t or "expression" in t or "modifier" in t))
    is_loop = t in cfg.get("loop", []) or ("while" in t or "for" in t or "loop" in t)
    is_compare = t in cfg.get("compare", []) or ("binary" in t or "comparison" in t)
    is_call = t in cfg.get("call", []) or ("call" in t or "invocation" in t or "application" in t or "app" in t or "list_lit" in t)
    is_return = t in cfg.get("return", []) or ("return" in t)
    is_assign = t in cfg.get("assign", []) or ("assign" in t or "declarator" in t or "binding" in t)

    if is_if:
        cc = _cond_compare(node, src, cfg)
        if cc:
            cnode, (op, l, r) = cc
            handled.add((cnode.start_byte, cnode.end_byte))
            block.nodes.append(_mk(BRANCH, cnode, src, S, f"{S}/if@{node.start_point[0]+1}/cond", op=op, left=l, right=r))
        else:
            cnode = node.child_by_field_name("condition") or (node.named_children[0] if node.named_children else node)
            handled.add((cnode.start_byte, cnode.end_byte))
            block.nodes.append(_mk(BRANCH, cnode, src, S, f"{S}/if@{node.start_point[0]+1}/cond", op=None, left=_txt(cnode, src), right=None))
        stats["constructs"] += 1
        
    elif is_loop:
        cc = _cond_compare(node, src, cfg)
        if cc:
            cnode, (op, l, r) = cc
            handled.add((cnode.start_byte, cnode.end_byte))
            block.nodes.append(_mk(COMPARE, cnode, src, S, f"{S}/loop@{node.start_point[0]+1}/cond", op=op, left=l, right=r))
        else:
            cnode = node.child_by_field_name("condition") or (node.named_children[0] if node.named_children else node)
            handled.add((cnode.start_byte, cnode.end_byte))
            block.nodes.append(_mk(COMPARE, cnode, src, S, f"{S}/loop@{node.start_point[0]+1}/cond", op=None, left=_txt(cnode, src), right=None))
        stats["constructs"] += 1
        
    elif is_compare and (node.start_byte, node.end_byte) not in handled:
        r = _compare_of(node, src)
        if r:
            op, l, rt = r
            block.nodes.append(_mk(COMPARE, node, src, S, f"{S}/compare@{node.start_point[0]+1}", op=op, left=l, right=rt))
            stats["constructs"] += 1
            
    elif is_call:
        fn = node.child_by_field_name("function") or node.child_by_field_name("name")
        callee = _txt(fn, src) if fn is not None else (_first_ident(node, src) or "")
        al = node.child_by_field_name("arguments")
        args = []
        if al is not None:
            args = [_txt(a, src) for a in al.named_children]
        elif len(node.named_children) >= 2:
            args = [_txt(a, src) for a in node.named_children[1:]]
            
        block.nodes.append(_mk(CALL, node, src, S, f"{S}/call:{callee}@{node.start_point[0]+1}", callee=callee, args=args))
        stats["constructs"] += 1
        
        if "macros" in cfg and callee in cfg["macros"]:
            params, val = cfg["macros"][callee]
            stitched_val = val
            for p, a in zip(params, args):
                stitched_val = stitched_val.replace(p, a)
            macro_src = f"void dummy() {{ {stitched_val}; }}".encode("utf-8")
            try:
                from tree_sitter_language_pack import get_parser
                parser = get_parser(cfg["lang"])
                mtree = parser.parse(macro_src)
                def find_body(n):
                    if n.type == "compound_statement": return n
                    for c in n.children:
                        res = find_body(c)
                        if res: return res
                    return None
                body = find_body(mtree.root_node)
                if body:
                    old_len = len(block.nodes)
                    _walk(body, block, macro_src, cfg, handled, stats)
                    for i in range(old_len, len(block.nodes)):
                        block.nodes[i].byte_start = node.start_byte
                        block.nodes[i].line = node.start_point[0] + 1
            except Exception:
                pass
                
    elif is_return:
        val = node.named_children[0] if node.named_children else None
        block.nodes.append(_mk(RETURN, node, src, S, f"{S}/return@{node.start_point[0]+1}", value=_txt(val, src) if val is not None else None))
        stats["constructs"] += 1
        
    elif is_assign:
        left = node.child_by_field_name("left") or node.child_by_field_name("declarator") or node.child_by_field_name("name")
        right = node.child_by_field_name("right") or node.child_by_field_name("value")
        if left is None and right is None and len(node.named_children) >= 2:
            left = node.named_children[0]
            right = node.named_children[-1]
        block.nodes.append(_mk(ASSIGN, node, src, S, f"{S}/assign@{node.start_point[0]+1}", target=_txt(left, src) if left else None, value=_txt(right, src) if right else None))
        stats["constructs"] += 1


def _resolve_data_flow(block: Block):
    # O(n): extend an immutable FlowMap (O(1), structural sharing) instead of a
    # full var-dict copy per node (previously O(n^2) per scope).
    nodes = sorted(block.nodes, key=lambda n: n.byte_start)
    flow = EMPTY_FLOW
    for n in nodes:
        if n.kind == ASSIGN and n.target:
            flow = flow.set(n.target, n.value)
        n.flows_from = flow

    for child in block.children:
        _resolve_data_flow(child)

def _harvest_macros(node, src):
    macros = {}
    for c in node.children:
        if c.type == "preproc_function_def":
            name = c.child_by_field_name("name")
            val = c.child_by_field_name("value")
            params = c.child_by_field_name("parameters")
            if name and val and params:
                param_list = [_txt(p, src) for p in params.named_children]
                macros[_txt(name, src)] = (param_list, _txt(val, src))
        elif c.type == "preproc_def":
            name = c.child_by_field_name("name")
            val = c.child_by_field_name("value")
            if name and val:
                macros[_txt(name, src)] = ([], _txt(val, src))
    return macros

# ---- public --------------------------------------------------------------
def build_cpg_ts(source: str, lang: str, override_cfg=None) -> Block:
    cfg = override_cfg if override_cfg is not None else _cfg(lang)
    if cfg is None: cfg = {}
    cfg = dict(cfg) # copy so we can mutate
    cfg["lang"] = lang
    from tree_sitter_language_pack import get_parser
    src = source.encode("utf-8")
    tree = get_parser(lang).parse(src)
    cfg["macros"] = _harvest_macros(tree.root_node, src)
    root = Block(name="module", kind="module", path="module")
    _walk(tree.root_node, root, src, cfg, set(), {"nodes": 0, "errors": 0, "constructs": 0})
    _resolve_data_flow(root)
    return root


def build_graph_safe(source: str, lang: str, override_cfg=None) -> Tuple[Optional[Block], bool, str, dict]:
    cfg = override_cfg if override_cfg is not None else _cfg(lang)
    if cfg is None: cfg = {}
    try:
        from tree_sitter_language_pack import get_parser
        src = source.encode("utf-8")
        tree = get_parser(lang).parse(src)
        cfg = dict(cfg)
        cfg["lang"] = lang
        cfg["macros"] = _harvest_macros(tree.root_node, src)
    except Exception as e:
        return None, False, f"parser unavailable for {lang!r}: {e} (fallback)", {}

    stats = {"nodes": 0, "errors": 0, "constructs": 0}
    root = Block(name="module", kind="module", path="module")
    try:
        _walk(tree.root_node, root, src, cfg, set(), stats)
        _resolve_data_flow(root)
    except Exception as e:
        return None, False, f"extraction error: {e} (fallback)", stats

    total = max(stats["nodes"], 1)
    err_ratio = stats["errors"] / total
    stats["error_ratio"] = round(err_ratio, 3)
    stats["functions"] = len(root.children)
    root_err = tree.root_node.has_error

    if stats["constructs"] == 0 and stats["functions"] == 0:
        return root, False, "nothing extractable — fall back to the normal agent", stats
    if err_ratio > 0.35:
        return root, False, f"parse too broken (ERROR ratio {err_ratio:.0%}) — fall back to the normal agent", stats
    reason = "ok" if not root_err else f"partial (some ERROR nodes; ratio {err_ratio:.0%})"
    return root, True, reason, stats
