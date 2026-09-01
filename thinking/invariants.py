"""
invariants.py — the CONTRACT/INVARIANT tier.

Some bugs are invisible to canonical-diff AND to vector localization, by
construction:

  * ABSENCE. A memory leak is a `free()` that ISN'T there (often a
    `// free(pPids);` comment). Comments carry no executable logic, so the freed
    call is not in the canonical IR — there is nothing to diff and nothing to
    embed. You cannot vector-search for a statement that was never written.

  * OFF-BY-ONE size. `malloc(size - 1)` is valid, self-consistent code; the
    symptom ("alien characters at the end", "corruption") is semantically far
    from the code ("allocate size minus one"), so a cosine match won't bridge it.

These need an INTENT-INDEPENDENT RULE, not a reference and not a search: "if an
allocation is made in this function, it must be released on every path (or
returned/escaped)"; "an allocation size should not be `- 1`". That is what this
module checks — deterministically, over tree-sitter, language-aware. It emits
auditor.Finding objects, so the region fixer consumes them like any other signal.

Conservative by design (Alan hates false positives): a leak is flagged ONLY when
the allocated variable is neither freed, nor returned, nor stored into an
out-parameter / field / global anywhere in the function.
"""
from __future__ import annotations

import os
from typing import Dict, List, Optional, Set, Tuple

try:
    from memory.logger import get_logger
    logger = get_logger(__name__)
except Exception:
    import logging
    logger = logging.getLogger("invariants")


# --------------------------------------------------------------------------- #
# rule vocabulary (C / CPython first — matches the psutil C-extension class)
# --------------------------------------------------------------------------- #
_ALLOC = {"malloc", "calloc", "realloc", "reallocf", "strdup", "strndup",
          "aligned_alloc", "valloc", "pvalloc", "alloca",
          "PyMem_Malloc", "PyMem_Calloc", "PyMem_Realloc", "PyMem_RawMalloc",
          "PyMem_RawCalloc", "PyMem_New", "PyObject_Malloc", "PyObject_Calloc"}
_FREE = {"free", "PyMem_Free", "PyMem_RawFree", "PyObject_Free", "PyMem_Del"}
_FOPEN = {"fopen", "open", "opendir", "socket"}
_FCLOSE = {"fclose", "close", "closedir"}
_INCREF = {"Py_INCREF", "Py_XINCREF", "Py_NewRef", "Py_XNewRef"}
_DECREF = {"Py_DECREF", "Py_XDECREF", "Py_CLEAR"}

_C_LANGS = {"c", "cpp", "objc"}


def _lang_of(path: str) -> Optional[str]:
    try:
        from thinking.canonical_diff import _lang_of as _l
        return _l(path)
    except Exception:
        ext = os.path.splitext(path)[1].lower()
        return {".c": "c", ".h": "c", ".cpp": "cpp", ".cc": "cpp", ".hpp": "cpp",
                ".cxx": "cpp", ".m": "objc"}.get(ext)


def _parser(lang: str):
    from tree_sitter_language_pack import get_parser
    return get_parser(lang)


# --------------------------------------------------------------------------- #
# tree helpers
# --------------------------------------------------------------------------- #
def _call_name(call) -> str:
    fn = call.child_by_field_name("function")
    if fn is None:
        return ""
    if fn.type == "identifier":
        return fn.text.decode("utf-8", "replace")
    # field call a.b(...) / a->b(...): take the last identifier
    ids = [n for n in _walk(fn) if n.type in ("identifier", "field_identifier")]
    return ids[-1].text.decode("utf-8", "replace") if ids else ""


def _walk(node):
    st = [node]
    while st:
        n = st.pop()
        yield n
        st.extend(reversed(n.children))


def _first_ident_arg(call) -> str:
    args = call.child_by_field_name("arguments")
    if args is None:
        return ""
    for c in args.children:
        for n in _walk(c):
            if n.type == "identifier":
                return n.text.decode("utf-8", "replace")
    return ""


def _assigned_target(call) -> str:
    """The variable receiving an allocation: `p = malloc(..)` or `T *p = malloc(..)`.
    Walk up to the enclosing assignment / declarator and take its bound name."""
    p = call.parent
    hops = 0
    while p is not None and hops < 5:
        hops += 1
        if p.type == "assignment_expression":
            left = p.child_by_field_name("left")
            if left is not None:
                ids = [n for n in _walk(left) if n.type == "identifier"]
                return ids[-1].text.decode("utf-8", "replace") if ids else ""
        if p.type == "init_declarator":
            d = p.child_by_field_name("declarator")
            if d is not None:
                ids = [n for n in _walk(d) if n.type == "identifier"]
                return ids[0].text.decode("utf-8", "replace") if ids else ""
        p = p.parent
    return ""


def _arg_has_off_by_one(call) -> Optional[str]:
    """True when the FIRST size argument is an `<expr> - 1` (undersized alloc).
    Returns the arg text for the message, else None. `- 1` on a size is the
    classic buffer-underallocation off-by-one."""
    args = call.child_by_field_name("arguments")
    if args is None:
        return None
    real = [c for c in args.children if c.is_named]
    if not real:
        return None
    # size is the last arg for calloc(n, size)/realloc(p, size), else the first
    txt = real[-1].text.decode("utf-8", "replace")
    for a in real:
        t = a.text.decode("utf-8", "replace")
        if a.type == "binary_expression" and a.child_by_field_name("operator") is None:
            pass
        if "- 1" in t.replace("-1", "- 1"):
            return t
    return None


def _escapes(func_node) -> Set[str]:
    """Variables that leave the function without needing a local free: assigned to
    a dereferenced out-param (`*out = p`), a field (`s->buf = p` / `s.buf = p`), a
    subscript, or a global. Conservative — anything that looks like it escapes is
    treated as not-a-leak."""
    esc: Set[str] = set()
    for n in _walk(func_node):
        if n.type == "assignment_expression":
            left = n.child_by_field_name("left")
            right = n.child_by_field_name("right")
            if left is None or right is None:
                continue
            if left.type in ("field_expression", "subscript_expression",
                             "pointer_expression", "unary_expression"):
                for r in _walk(right):
                    if r.type == "identifier":
                        esc.add(r.text.decode("utf-8", "replace"))
    return esc


def _returned(func_node) -> Set[str]:
    out: Set[str] = set()
    for n in _walk(func_node):
        if n.type == "return_statement":
            for r in _walk(n):
                if r.type == "identifier":
                    out.add(r.text.decode("utf-8", "replace"))
    return out


# --------------------------------------------------------------------------- #
# per-function checks
# --------------------------------------------------------------------------- #
def _check_c_function(name: str, func_node) -> List[Tuple[int, str, str]]:
    """(line, level, message) invariant violations in one C function."""
    allocs: Dict[str, Tuple[int, str]] = {}      # var -> (line, alloc fn)
    opens: Dict[str, Tuple[int, str]] = {}
    freed: Set[str] = set()
    closed: Set[str] = set()
    incref: Dict[str, int] = {}
    decref: Set[str] = set()
    offby: List[Tuple[int, str, str]] = []

    for n in _walk(func_node):
        if n.type != "call_expression":
            continue
        nm = _call_name(n)
        line = n.start_point[0] + 1
        if nm in _ALLOC:
            v = _assigned_target(n)
            if v:
                allocs.setdefault(v, (line, nm))
            ob = _arg_has_off_by_one(n)
            if ob is not None:
                offby.append((line, "pattern_hi",
                              f"allocation size uses `- 1` ({nm}({ob.strip()[:40]})) "
                              f"— undersized buffer, classic off-by-one (writes past "
                              f"the end → corruption / stray bytes)"))
        elif nm in _FREE:
            v = _first_ident_arg(n)
            if v:
                freed.add(v)
        elif nm in _FOPEN:
            v = _assigned_target(n)
            if v:
                opens.setdefault(v, (line, nm))
        elif nm in _FCLOSE:
            v = _first_ident_arg(n)
            if v:
                closed.add(v)
        elif nm in _INCREF:
            v = _first_ident_arg(n)
            if v:
                incref.setdefault(v, line)
        elif nm in _DECREF:
            v = _first_ident_arg(n)
            if v:
                decref.add(v)

    returned = _returned(func_node)
    escaped = _escapes(func_node)
    out: List[Tuple[int, str, str]] = []

    for v, (line, fn) in allocs.items():
        if v not in freed and v not in returned and v not in escaped:
            out.append((line, "pattern_hi",
                        f"`{v}` is allocated with {fn}() but never free()'d, returned, "
                        f"or stored out — MEMORY LEAK (a missing/commented-out free)"))
    for v, (line, fn) in opens.items():
        if v not in closed and v not in returned and v not in escaped:
            out.append((line, "pattern_hi",
                        f"`{v}` is opened with {fn}() but never closed — resource leak"))
    for v, line in incref.items():
        if v not in decref and v not in returned:
            out.append((line, "pattern_lo",
                        f"`{v}` gets a new reference (Py_INCREF/NewRef) with no "
                        f"matching Py_DECREF/Py_CLEAR on this path — possible refcount "
                        f"leak (verify the ownership)"))
    out.extend(offby)
    return out


# --------------------------------------------------------------------------- #
# public: scan a file / a set of files
# --------------------------------------------------------------------------- #
def check_source(rel: str, src: str) -> List[Tuple[int, str, str]]:
    """(line, level, message) invariant violations in one source file. Empty for
    languages without a rule set (currently C/C++/ObjC)."""
    lang = _lang_of(rel)
    if lang not in _C_LANGS:
        return []
    try:
        from thinking.canonical_diff import _functions
        root = _parser(lang).parse(src.encode("utf-8", "replace")).root_node
    except Exception as e:
        logger.debug(f"invariants: parse skipped for {rel}: {e}")
        return []
    out: List[Tuple[int, str, str]] = []
    for fname, node in _functions(root):
        try:
            out.extend(_check_c_function(fname, node))
        except Exception as e:
            logger.debug(f"invariants: check failed in {rel}:{fname}: {e}")
    return out


def find_invariant_bugs(root: str, only_files: Optional[List[str]] = None,
                        max_files: int = 4000):
    """Scan for invariant violations and return auditor.Finding objects. `only_files`
    (relpaths) restricts to a candidate set (the cold ladder passes the localized/
    diverged files). This is the ABSENCE/off-by-one detector the vector and diff
    lanes structurally cannot cover."""
    from thinking.auditor import Finding, Signal
    root = os.path.abspath(root)
    findings: List = []

    def _scan(rel: str, abspath: str):
        if _lang_of(abspath) not in _C_LANGS:
            return
        try:
            src = open(abspath, "r", encoding="utf-8", errors="replace").read()
        except Exception:
            return
        for line, level, msg in check_source(rel, src):
            score = 6.0 if level == "pattern_hi" else 3.0
            findings.append(Finding(
                file=rel.replace("\\", "/"), line=line, title=msg,
                signals=[Signal(level, rel, line, msg, "invariant")],
                score=score,
                enrichment=f"INVARIANT VIOLATION (deterministic rule): {msg}"))

    if only_files:
        for rel in only_files:
            _scan(rel, os.path.join(root, rel))
    else:
        from thinking.canonical_diff import _SKIP_WALK
        n = 0
        for dp, dns, fns in os.walk(root):
            dns[:] = [d for d in dns if d not in _SKIP_WALK]
            for fn in sorted(fns):
                p = os.path.join(dp, fn)
                if _lang_of(p) not in _C_LANGS:
                    continue
                _scan(os.path.relpath(p, root), p)
                n += 1
                if n >= max_files:
                    logger.warning(f"invariants: hit max_files={max_files}.")
                    break
    if findings:
        logger.info(f"invariants: {len(findings)} violation(s) "
                    f"(leaks / off-by-one / unclosed).")
    return findings
