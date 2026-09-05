"""
crossfile.py — INTERCONNECTED-FILE bug detection.

Single-file detectors (fingerprint, invariants) can't see a bug that only exists
in the RELATIONSHIP between two files: a function defined in A but CALLED wrong in
B. When someone changes a function's parameters in one file and forgets a caller in
another, nothing is wrong in either file alone — the defect is the mismatch across
the seam.

This module builds a repo-wide DEFINITION INDEX (function -> its arity, per file),
then checks every CALL site against it. It flags a call to a repo-defined function
whose argument count cannot match any definition — the caller in B passes the wrong
number of arguments to the function defined in A. Deterministic (tree-sitter /
stdlib ast), cross-file, no model and no vectors.

Precision first (Alan hates false positives): a mismatch is flagged ONLY when
  * the callee is defined in THIS repo (never a library/builtin call), and
  * the def is NOT variadic and has NO default/optional parameters (fixed arity),
    or the call count falls outside [min_required, max_positional], and
  * the callee name resolves to a SINGLE arity across all its definitions (an
    overloaded/ambiguous name is skipped), and
  * the call uses plain positional args (no *args/**kwargs unpacking).

Findings carry BOTH sides — the call site AND the definition location + signature —
so the fixer can make a coordinated cross-file fix.
"""
from __future__ import annotations

import ast
import os
from typing import Dict, List, Optional, Tuple

try:
    from memory.logger import get_logger
    logger = get_logger(__name__)
except Exception:
    import logging
    logger = logging.getLogger("crossfile")


# --------------------------------------------------------------------------- #
# definition arity model
# --------------------------------------------------------------------------- #
class _Def:
    __slots__ = ("file", "line", "name", "min_args", "max_args", "variadic", "is_method")

    def __init__(self, file, line, name, min_args, max_args, variadic, is_method):
        self.file = file; self.line = line; self.name = name
        self.min_args = min_args; self.max_args = max_args
        self.variadic = variadic; self.is_method = is_method

    def accepts(self, n: int) -> bool:
        if self.variadic:
            return n >= self.min_args
        return self.min_args <= n <= self.max_args

    def sig(self) -> str:
        rng = (f"{self.min_args}" if self.min_args == self.max_args
               else f"{self.min_args}-{self.max_args}")
        return f"{self.name}({rng}{'+' if self.variadic else ''} arg(s))"


class _Call:
    __slots__ = ("file", "line", "name", "argc", "is_method", "text")

    def __init__(self, file, line, name, argc, is_method, text):
        self.file = file; self.line = line; self.name = name
        self.argc = argc; self.is_method = is_method; self.text = text


# --------------------------------------------------------------------------- #
# Python (stdlib ast) — rich and exact
# --------------------------------------------------------------------------- #
def _py_defs_calls(rel: str, src: str) -> Tuple[List[_Def], List[_Call]]:
    try:
        tree = ast.parse(src)
    except Exception:
        return [], []
    defs: List[_Def] = []
    calls: List[_Call] = []
    # method names: a call `obj.m()` binds an implicit self, so its def has one
    # extra param — track which defs are methods (inside a class).
    method_names = set()

    class _V(ast.NodeVisitor):
        def __init__(self):
            self.class_depth = 0

        def visit_ClassDef(self, node):
            self.class_depth += 1
            for c in node.body:
                if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    method_names.add(c.name)
            self.generic_visit(node)
            self.class_depth -= 1

        def _fn(self, node, is_method):
            a = node.args
            pos = list(a.posonlyargs) + list(a.args)
            n = len(pos)
            ndef = len(a.defaults)
            variadic = bool(a.vararg) or bool(a.kwarg) or bool(a.kwonlyargs)
            mn, mx = n - ndef, n
            if is_method:                       # self is implicit at call sites
                mn = max(0, mn - 1); mx = max(0, mx - 1)
            defs.append(_Def(rel, getattr(node, "lineno", 0), node.name,
                             mn, mx, variadic, is_method))

        def visit_FunctionDef(self, node):
            self._fn(node, self.class_depth > 0)
            self.generic_visit(node)
        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Call(self, node):
            # only plain positional calls, no *args/**kwargs unpacking, no keywords
            has_star = any(isinstance(x, ast.Starred) for x in node.args)
            has_star |= any(k.arg is None for k in node.keywords)  # **kwargs
            name, is_method = None, False
            if isinstance(node.func, ast.Name):
                name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                name = node.func.attr; is_method = True
            if name and not has_star and not node.keywords:
                calls.append(_Call(rel, getattr(node, "lineno", 0), name,
                                   len(node.args), is_method,
                                   _line(src, getattr(node, "lineno", 0))))
            self.generic_visit(node)

    _V().visit(tree)
    return defs, calls


def _line(src: str, ln: int) -> str:
    lines = src.splitlines()
    return lines[ln - 1].strip() if 0 < ln <= len(lines) else ""


# --------------------------------------------------------------------------- #
# C (tree-sitter)
# --------------------------------------------------------------------------- #
_C_LANGS = {"c", "cpp", "objc"}


def _lang_of(path: str) -> Optional[str]:
    try:
        from thinking.canonical_diff import _lang_of as _l
        return _l(path)
    except Exception:
        ext = os.path.splitext(path)[1].lower()
        return {".c": "c", ".h": "c", ".cpp": "cpp", ".cc": "cpp"}.get(ext)


def _parser(lang: str):
    from tree_sitter_language_pack import get_parser
    return get_parser(lang)


def _walk(node):
    st = [node]
    while st:
        n = st.pop()
        yield n
        st.extend(reversed(n.children))


def _txt(n) -> str:
    return n.text.decode("utf-8", "replace") if n is not None else ""


def _c_func_name_and_params(fn_node):
    """(name, param_count, variadic) for a C function_definition, or None."""
    # a clean definition has no ERROR node directly among the header children (the
    # body is a single nested compound_statement); a direct ERROR here means the
    # "definition" is a macro-induced mis-parse -> reject.
    for c in fn_node.children:
        if c.type == "ERROR":
            return None
    decl = fn_node.child_by_field_name("declarator")
    # find the function_declarator (may be nested under pointer_declarator)
    fd = None
    for n in _walk(fn_node):
        if n.type == "function_declarator":
            fd = n
            break
    if fd is None:
        return None
    d = fd.child_by_field_name("declarator")
    name = None
    if d is not None:
        ids = [x for x in _walk(d) if x.type == "identifier"]
        name = _txt(ids[0]) if ids else None
    if not name:
        return None
    params = fd.child_by_field_name("parameters")
    if params is None:
        return name, 0, False
    variadic = False
    count = 0
    for c in params.named_children:
        if c.type == "variadic_parameter":
            variadic = True
        elif c.type == "parameter_declaration":
            t = _txt(c).strip()
            if t and t != "void":
                count += 1
        elif c.type == "comment":
            continue
        else:
            # a REAL parameter list contains only parameter_declaration /
            # variadic_parameter. Anything else (identifier, number, ERROR) means
            # this "definition" is a mis-parse of a CALL whose preceding token was a
            # function-like macro (e.g. Py_BEGIN_ALLOW_THREADS). Reject it — never
            # register a phantom 0-arg def that would flag every real call.
            return None
    return name, count, variadic


_PREPROC_MARKERS = ("#if", "#ifdef", "#ifndef", "#else", "#elif", "#endif")


def _has_preproc(node) -> bool:
    """True if a node's source text contains a C preprocessor conditional — those
    directives inside a call's argument list break arity counting."""
    t = _txt(node)
    return any(m in t for m in _PREPROC_MARKERS)


def _c_defs_calls(rel: str, src: str) -> Tuple[List[_Def], List[_Call]]:
    lang = _lang_of(rel)
    if lang not in _C_LANGS:
        return [], []
    try:
        root = _parser(lang).parse(src.encode("utf-8", "replace")).root_node
    except Exception:
        return [], []
    defs: List[_Def] = []
    calls: List[_Call] = []
    for n in _walk(root):
        if n.type == "function_definition":
            info = _c_func_name_and_params(n)
            if info:
                nm, cnt, variadic = info
                defs.append(_Def(rel, n.start_point[0] + 1, nm, cnt, cnt,
                                 variadic, False))
        elif n.type == "call_expression":
            fn = n.child_by_field_name("function")
            if fn is None or fn.type != "identifier":
                continue                        # skip a->b()/obj.m() indirect calls
            nm = _txt(fn)
            args = n.child_by_field_name("arguments")
            # a call whose argument list carries a preprocessor conditional
            # (`#if __FreeBSD_version < N` ... `#else` ... `#endif`) or otherwise
            # fails to parse cleanly cannot be counted without preprocessing —
            # tree-sitter reports the wrong arity. Skip it rather than false-flag.
            if args is not None and (args.has_error or _has_preproc(args)):
                continue
            argc = len([c for c in (args.named_children if args else [])])
            calls.append(_Call(rel, n.start_point[0] + 1, nm, argc, False,
                               _line(src, n.start_point[0] + 1)))
    return defs, calls


# --------------------------------------------------------------------------- #
# Python import-break: `from M import N` where repo-module M does not define N
# --------------------------------------------------------------------------- #
def _mod_name(rel: str) -> Optional[str]:
    """Dotted module name for a repo-relative .py path, or None."""
    if not rel.endswith(".py"):
        return None
    parts = rel[:-3].replace("\\", "/").split("/")
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts:
        return None
    if any(not p.isidentifier() for p in parts):
        return None
    return ".".join(parts)


class _Mod:
    __slots__ = ("names", "dynamic")

    def __init__(self):
        self.names = set()      # top-level bound names
        self.dynamic = False    # star-import or module __getattr__ -> unknowable


def _py_module_index(root: str, max_bytes: int):
    """modname -> _Mod (top-level names + dynamic flag), and the set of all
    known module names (for submodule-import resolution)."""
    mods: Dict[str, _Mod] = {}
    for rel, ap in _iter_source(root, None, max_bytes):
        if not rel.endswith(".py"):
            continue
        mn = _mod_name(rel)
        if not mn:
            continue
        try:
            if os.path.getsize(ap) > max_bytes:
                continue
            src = open(ap, "r", encoding="utf-8", errors="replace").read()
            tree = ast.parse(src)
        except Exception:
            continue
        m = mods.setdefault(mn, _Mod())
        for node in tree.body:                  # TOP LEVEL only
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                m.names.add(node.name)
            elif isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        m.names.add(t.id)
                    elif isinstance(t, (ast.Tuple, ast.List)):
                        for e in t.elts:
                            if isinstance(e, ast.Name):
                                m.names.add(e.id)
            elif isinstance(node, (ast.AnnAssign,)) and isinstance(node.target, ast.Name):
                m.names.add(node.target.id)
            elif isinstance(node, ast.Import):
                for a in node.names:
                    m.names.add(a.asname or a.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if any(a.name == "*" for a in node.names):
                    m.dynamic = True            # re-exports anything
                else:
                    for a in node.names:
                        m.names.add(a.asname or a.name)
        if "__getattr__" in m.names:            # PEP 562 dynamic attribute access
            m.dynamic = True
    return mods


def _resolve_from(rel: str, node: "ast.ImportFrom", known_mods) -> Optional[str]:
    """Absolute dotted module for a `from ... import` node, honoring relative
    level. Returns None if it can't be resolved to a repo module."""
    if node.level == 0:
        return node.module
    base = _mod_name(rel) or ""
    pkg = base.split(".")
    # a module's own package is its parent; __init__ already collapsed above so
    # for a package file the package is itself, for a normal module drop the tail.
    if not rel.endswith("__init__.py"):
        pkg = pkg[:-1]
    up = node.level - 1
    if up > len(pkg):
        return None
    pkg = pkg[:len(pkg) - up] if up else pkg
    parts = list(pkg)
    if node.module:
        parts += node.module.split(".")
    return ".".join(parts) if parts else None


def _import_breaks(root: str, only_files: Optional[List[str]],
                   max_bytes: int) -> List[Dict]:
    mods = _py_module_index(root, max_bytes)
    if not mods:
        return []
    known = set(mods.keys())
    want = set(f.replace("\\", "/") for f in only_files) if only_files else None
    out: List[Dict] = []
    for rel, ap in _iter_source(root, only_files, max_bytes):
        if not rel.endswith(".py"):
            continue
        if want is not None and rel not in want:
            continue
        try:
            src = open(ap, "r", encoding="utf-8", errors="replace").read()
            tree = ast.parse(src)
        except Exception:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            if any(a.name == "*" for a in node.names):
                continue                        # star import -> nothing to check
            mn = _resolve_from(rel, node, known)
            if not mn or mn not in mods:
                continue                        # not a repo module -> skip
            m = mods[mn]
            if m.dynamic:
                continue                        # module re-exports dynamically
            for a in node.names:
                nm = a.name
                if nm in m.names:
                    continue
                if (mn + "." + nm) in known:
                    continue                    # it's a submodule import -> valid
                out.append({
                    "file": rel, "line": getattr(node, "lineno", 0),
                    "klass": "import_break", "severity": "high",
                    "message": (f"`from {mn} import {nm}` — module `{mn}` "
                                f"does not define `{nm}` (cross-file import break)"),
                    "evidence": _line(src, getattr(node, "lineno", 0)),
                    "def_file": mn.replace(".", "/") + ".py", "def_line": 0,
                })
    if out:
        logger.info(f"crossfile: {len(out)} import break(s).")
    return out


# --------------------------------------------------------------------------- #
# C struct-field mismatch: `var->field` / `var.field` where var's fully-defined
# struct type has no such field.
# --------------------------------------------------------------------------- #
def _c_field_names(fdl_node) -> Optional[set]:
    """Field names in a field_declaration_list, or None if the struct has an
    anonymous struct/union member (its fields leak in transparently -> unsafe)."""
    fields = set()
    for fd in fdl_node.named_children:
        if fd.type != "field_declaration":
            continue
        ids = []
        for d in fd.children:
            if d.type in ("field_identifier",):
                ids.append(d)
            else:
                ids.extend(x for x in _walk(d) if x.type == "field_identifier")
        if not ids:
            # a field_declaration with no field name: anonymous union/struct
            # member OR a bare type — its members become transparent -> bail.
            has_aggregate = any(c.type in ("struct_specifier", "union_specifier",
                                           "enum_specifier") for c in fd.children)
            if has_aggregate:
                return None
            continue
        for i in ids:
            fields.add(_txt(i))
    return fields


def _c_struct_index(root: str, only_files, max_bytes: int):
    """Build {struct_tag -> fields|None} and {typedef_name -> fields|None} across
    C files. None means 'defined but unsafe to check' (anonymous members)."""
    by_tag: Dict[str, Optional[set]] = {}
    by_typedef: Dict[str, Optional[set]] = {}
    for rel, ap in _iter_source(root, None, max_bytes):
        if _lang_of(rel) not in _C_LANGS:
            continue
        try:
            if os.path.getsize(ap) > max_bytes:
                continue
            src = open(ap, "r", encoding="utf-8", errors="replace").read()
            root_node = _parser(_lang_of(rel)).parse(
                src.encode("utf-8", "replace")).root_node
        except Exception:
            continue
        for n in _walk(root_node):
            if n.type == "struct_specifier":
                name_node = n.child_by_field_name("name")
                fdl = n.child_by_field_name("body")
                if fdl is None or fdl.type != "field_declaration_list":
                    continue                    # a reference, not a definition
                if name_node is not None:
                    tag = _txt(name_node)
                    fields = _c_field_names(fdl)
                    # merge: if any def is unsafe, keep it unsafe
                    if tag in by_tag and by_tag[tag] is None:
                        pass
                    else:
                        by_tag[tag] = fields
            elif n.type == "type_definition":
                # typedef struct {..} Name, *PName;  /  typedef struct Tag {..} Name;
                sspec = next((c for c in n.children
                              if c.type in ("struct_specifier",
                                            "union_specifier")), None)
                if sspec is None:
                    continue
                fdl = sspec.child_by_field_name("body")
                if fdl is None or fdl.type != "field_declaration_list":
                    continue                    # a typedef of a *reference*, no body
                # a union typedef's members are transparent at access sites -> unsafe
                fields = None if sspec.type == "union_specifier" else _c_field_names(fdl)
                # collect ONLY the typedef NAME(s) — the declarator children that are
                # SIBLINGS of the struct body. Never descend into the struct body
                # (its field *types* are type_identifiers too — that was the bug).
                for c in n.children:
                    if c.type in ("struct_specifier", "union_specifier",
                                  "enum_specifier", "typedef", "primitive_type",
                                  ",", ";"):
                        continue
                    if c.type == "type_identifier":
                        by_typedef[_txt(c)] = fields
                    else:                       # pointer_declarator -> *PName
                        ids = [x for x in _walk(c) if x.type == "type_identifier"]
                        if ids:
                            by_typedef[_txt(ids[0])] = fields
    return by_tag, by_typedef


import re as _re
_DEFINE_RE = _re.compile(r"^\s*#\s*define\s+([A-Za-z_]\w*)")


def _c_macro_names(root: str, max_bytes: int) -> set:
    """All object/function macro names defined anywhere in the repo's C sources.
    A field access whose name is a #define is almost always a macro field-alias
    (`#define m_len m_hdr.mh_len`) or accessor — never flag it."""
    names = set()
    for rel, ap in _iter_source(root, None, max_bytes):
        if _lang_of(rel) not in _C_LANGS:
            continue
        try:
            if os.path.getsize(ap) > max_bytes:
                continue
            for line in open(ap, "r", encoding="utf-8", errors="replace"):
                m = _DEFINE_RE.match(line)
                if m:
                    names.add(m.group(1))
        except Exception:
            continue
    return names


def _resolve_c_type(type_node, by_tag, by_typedef):
    """Map a declaration/parameter type node to a fields-set (or None-unsafe), or
    return (False, _) when the type isn't a known fully-defined struct."""
    if type_node is None:
        return False, None
    if type_node.type == "struct_specifier":
        nm = type_node.child_by_field_name("name")
        if nm is not None:
            tag = _txt(nm)
            if tag in by_tag:
                return True, by_tag[tag]
        return False, None
    if type_node.type == "type_identifier":
        nm = _txt(type_node)
        if nm in by_typedef:
            return True, by_typedef[nm]
    return False, None


def _decl_var_and_type(decl_node, by_tag, by_typedef):
    """Yield (var_name, fields|None) for each variable a declaration/parameter
    introduces whose type resolves to a known struct."""
    type_node = decl_node.child_by_field_name("type")
    known, fields = _resolve_c_type(type_node, by_tag, by_typedef)
    if not known:
        return
    # each declarator gives one var; dig through pointer/array to the identifier
    for d in decl_node.children:
        if d.type in ("primitive_type", "type_identifier", "struct_specifier",
                      "type_qualifier", "storage_class_specifier", ",", ";"):
            continue
        ids = [x for x in _walk(d) if x.type == "identifier"]
        if ids:
            yield _txt(ids[0]), fields


def _struct_field_mismatches(root: str, only_files, max_bytes: int) -> List[Dict]:
    by_tag, by_typedef = _c_struct_index(root, only_files, max_bytes)
    if not by_tag and not by_typedef:
        return []
    macros = _c_macro_names(root, max_bytes)
    want = set(f.replace("\\", "/") for f in only_files) if only_files else None
    out: List[Dict] = []
    for rel, ap in _iter_source(root, only_files, max_bytes):
        if _lang_of(rel) not in _C_LANGS:
            continue
        if want is not None and rel not in want:
            continue
        try:
            src = open(ap, "r", encoding="utf-8", errors="replace").read()
            root_node = _parser(_lang_of(rel)).parse(
                src.encode("utf-8", "replace")).root_node
        except Exception:
            continue
        for fn in _walk(root_node):
            if fn.type != "function_definition":
                continue
            # build this function's local var -> fields map (params + locals)
            varmap: Dict[str, Optional[set]] = {}
            fd = None
            for x in _walk(fn):
                if x.type == "function_declarator":
                    fd = x
                    break
            if fd is not None:
                params = fd.child_by_field_name("parameters")
                for p in (params.named_children if params else []):
                    if p.type == "parameter_declaration":
                        for v, flds in _decl_var_and_type(p, by_tag, by_typedef):
                            varmap[v] = flds
            body = fn.child_by_field_name("body")
            if body is None:
                continue
            for d in _walk(body):
                if d.type == "declaration":
                    for v, flds in _decl_var_and_type(d, by_tag, by_typedef):
                        varmap[v] = flds
            if not varmap:
                continue
            # now check field accesses whose object is a tracked plain identifier
            for fe in _walk(body):
                if fe.type != "field_expression":
                    continue
                arg = fe.child_by_field_name("argument")
                fld = fe.child_by_field_name("field")
                if arg is None or fld is None or arg.type != "identifier":
                    continue                    # only single-hop var.x / var->x
                vname = _txt(arg)
                if vname not in varmap:
                    continue
                fields = varmap[vname]
                if fields is None:               # unsafe struct -> skip
                    continue
                fname = _txt(fld)
                if fname in fields:
                    continue
                if fname in macros:              # macro field-alias / accessor
                    continue
                ln = fe.start_point[0] + 1
                out.append({
                    "file": rel, "line": ln, "klass": "struct_field_unknown",
                    "severity": "high",
                    "message": (f"`{vname}` has no field `{fname}` — its struct "
                                f"defines {{{', '.join(sorted(fields)) or '(none)'}}} "
                                f"(cross-file struct-field mismatch)"),
                    "evidence": _line(src, ln),
                    "def_file": rel, "def_line": ln,
                })
    if out:
        logger.info(f"crossfile: {len(out)} struct-field mismatch(es).")
    return out


# --------------------------------------------------------------------------- #
# public: build index + check
# --------------------------------------------------------------------------- #
#: names common enough that a same-name repo function is likely a coincidence, or
#: whose "call" is actually a macro / control keyword.
_SKIP_NAMES = {"if", "for", "while", "switch", "return", "sizeof", "main",
               "init", "setup", "run", "get", "set", "test"}


def _iter_source(root: str, only_files: Optional[List[str]], max_bytes: int):
    root = os.path.abspath(root)
    if only_files:
        for rel in only_files:
            ap = os.path.join(root, rel)
            yield rel.replace("\\", "/"), ap
        return
    try:
        from thinking.canonical_diff import _SKIP_WALK
    except Exception:
        _SKIP_WALK = {".git", "__pycache__", "node_modules"}
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in _SKIP_WALK]
        for fn in sorted(fns):
            if fn.endswith((".py", ".c", ".h", ".cc", ".cpp", ".cxx")):
                p = os.path.join(dp, fn)
                yield os.path.relpath(p, root).replace("\\", "/"), p


def find_crossfile_bugs(root: str, only_files: Optional[List[str]] = None,
                        max_bytes: int = 600_000) -> List[Dict]:
    """Scan the repo for cross-file argument-count / signature mismatches. Returns
    dicts {file, line, klass, severity, message, evidence, def_file, def_line}.
    `only_files` restricts the CALL-site scan, but the DEF index is always built
    over the whole (scannable) repo so a call is checked against every definition."""
    root = os.path.abspath(root)
    # 1. build the DEFINITION index over the WHOLE repo (a call in B must be
    #    checkable against a def in A even if A isn't in only_files).
    defs_by_name: Dict[str, List[_Def]] = {}
    all_calls: List[_Call] = []
    want_calls = set(f.replace("\\", "/") for f in only_files) if only_files else None

    for rel, ap in _iter_source(root, None, max_bytes):
        try:
            if os.path.getsize(ap) > max_bytes:
                continue
            src = open(ap, "r", encoding="utf-8", errors="replace").read()
        except Exception:
            continue
        if rel.endswith(".py"):
            d, c = _py_defs_calls(rel, src)
        else:
            d, c = _c_defs_calls(rel, src)
        for x in d:
            defs_by_name.setdefault(x.name, []).append(x)
        # only keep calls from the requested set (or all)
        if want_calls is None or rel in want_calls:
            all_calls.extend(c)

    # 2. check each call against the def index
    out: List[Dict] = []
    for call in all_calls:
        if call.name in _SKIP_NAMES or len(call.name) < 3:
            continue
        cands = defs_by_name.get(call.name)
        if not cands:
            continue                            # not a repo function -> not ours
        # dedupe defs by (file,line); require a SINGLE arity profile (skip overloads)
        arities = {(d.min_args, d.max_args, d.variadic) for d in cands}
        if len(arities) != 1:
            continue                            # ambiguous/overloaded name -> skip
        # a method call must match a method def and vice-versa (self handling)
        if call.is_method and not any(d.is_method for d in cands):
            continue
        if any(c.accepts(call.argc) for c in cands):
            continue                            # some def accepts this arg count -> ok
        d0 = cands[0]
        # prefer a cross-file definition for the message (the interconnection)
        cross = next((d for d in cands if d.file != call.file), d0)
        rel_kind = "another file" if cross.file != call.file else "the same file"
        out.append({
            "file": call.file, "line": call.line, "klass": "arg_count_mismatch",
            "severity": "high",
            "message": (f"`{call.name}(...)` is called with {call.argc} argument(s), "
                        f"but it is defined to take {cross.sig().split('(')[1][:-1]} "
                        f"in {rel_kind} ({cross.file}:{cross.line}) — cross-file "
                        f"signature mismatch"),
            "evidence": call.text,
            "def_file": cross.file, "def_line": cross.line,
        })
    if out:
        logger.info(f"crossfile: {len(out)} cross-file signature mismatch(es).")

    # 3. other cross-file detectors (each conservative, appends its own klass)
    try:
        out += _import_breaks(root, only_files, max_bytes)
    except Exception as e:
        logger.debug(f"crossfile: import-break scan failed: {e}")
    try:
        out += _struct_field_mismatches(root, only_files, max_bytes)
    except Exception as e:
        logger.debug(f"crossfile: struct-field scan failed: {e}")
    return out
