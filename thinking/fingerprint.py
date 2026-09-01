"""
fingerprint.py — the EXACT layer: structural anti-pattern matchers.

The vector/canonical layer answers "which code is this symptom ABOUT" (fuzzy,
ranks, never judges). This layer answers "is the bug HERE" — deterministically —
by matching the RELATIONAL structural facts the LLM's guess describes. A bug is a
small local deviation that embeds ~identically to correct code, so cosine can't
see it; but the deviation is an exact predicate over the AST, so a rule can.

Each matcher keys on a RELATION, not a token — `p == NULL` is a correct null check;
the bug is `p == NULL` whose branch DEREFERENCES p. That relation is what separates
the one bug from the hundred correct null checks.

Anti-pattern library (the classes the LLM classifies a symptom into):
  loop_breaks_first   a loop over a collection that breaks on the 1st iteration
  except_mismatch     `except ValueError` guarding OS/system calls (should be OSError)
  abspath_for_join    os.path.abspath where directory JOINING is meant
  null_deref_flip     C: `if (p == NULL) { ... p->x ... }` — flipped null check
  inverted_compare    C: a comparison in a threshold/bounds context (LOCALISE only —
                      `<` vs `>` are both valid, so this one needs a reference or the
                      model to read it; we surface the candidate, we don't assert it)

Deterministic (tree-sitter / stdlib ast), no model. Returns dicts:
  {file, line, klass, severity, message, evidence}
"""
from __future__ import annotations

import ast
import os
from typing import Dict, List, Optional

try:
    from memory.logger import get_logger
    logger = get_logger(__name__)
except Exception:
    import logging
    logger = logging.getLogger("fingerprint")


# --------------------------------------------------------------------------- #
# PYTHON matchers (stdlib ast — exact, rich)
# --------------------------------------------------------------------------- #
_OS_HINT_CALLS = ("os.", "open(", "os.open", "readlink", "stat(", "ioctl",
                  "sysconf", "read(", "write(", "socket", "connect", "recv",
                  "subprocess", "fdopen", "os.scandir", "os.listdir")
_OS_ERROR_TYPES = {"OSError", "IOError", "EnvironmentError", "PermissionError",
                   "FileNotFoundError", "ProcessLookupError", "InterruptedError"}


def _const_true(node) -> bool:
    return (isinstance(node, ast.Constant) and bool(node.value) is True) or \
           (isinstance(node, ast.Constant) and node.value in (1,)) or \
           (isinstance(node, ast.NameConstant) if hasattr(ast, "NameConstant") else False)


def _loop_breaks_first(loop) -> Optional[int]:
    """A `for x in seq:` / `while <cond>:` whose body BREAKS on the first iteration:
    the first body statement is an unconditional `break`, or an `if True: break`.
    (A `while True:` with a break is normal — skip it; the bug is a collection loop
    that runs once.)"""
    body = getattr(loop, "body", [])
    if not body:
        return None
    # while True: ... is a deliberate infinite loop; a break there is normal
    if isinstance(loop, ast.While) and _const_true(loop.test):
        return None
    first = body[0]
    if isinstance(first, ast.Break):
        return getattr(first, "lineno", getattr(loop, "lineno", 0))
    # if True: break   (or if 1: break) as the first thing in the loop
    if isinstance(first, ast.If) and _const_true(first.test):
        if any(isinstance(s, ast.Break) for s in first.body):
            return getattr(first, "lineno", 0)
    return None


def _scan_python(rel: str, src: str) -> List[Dict]:
    """Python matchers via TREE-SITTER (error-tolerant), not stdlib ast: an injected
    bug can BREAK the file's syntax (a mis-indented `if True: break`), and ast.parse
    would then fail on the WHOLE file, blinding every AST tool. Tree-sitter still
    parses it (with ERROR nodes), so the patterns are still found. We also report the
    syntax break itself -- a file that won't parse is, by definition, a bug."""
    out: List[Dict] = []
    lines = src.splitlines()

    # 0. syntax break (the mis-indented injected `break` surfaces here). A .py that
    #    does not parse cannot import -- that IS the "loops die / module broken" bug.
    try:
        ast.parse(src)
    except SyntaxError as e:
        ln = getattr(e, "lineno", 0) or 0
        ev = lines[ln - 1].strip() if 0 < ln <= len(lines) else ""
        klass = ("loop_breaks_first" if "break" in ev.lower()
                 else "syntax_broken")
        out.append({"file": rel, "line": ln, "klass": klass, "severity": "high",
                    "message": f"file does NOT parse ({e.msg}) — an edit broke the "
                               f"syntax here; the module can't even import"
                               + (" (a mis-indented `break` inside a loop)"
                                  if klass == "loop_breaks_first" else ""),
                    "evidence": ev})

    try:
        root = _parser("python").parse(src.encode("utf-8", "replace")).root_node
    except Exception:
        return out

    def _line(n) -> str:
        i = n.start_point[0]
        return lines[i].strip() if 0 <= i < len(lines) else ""

    seen_break = set()
    for n in _walk(root):
        # --- loop_breaks_first: `if True: break` / `if 1: break` anywhere in a loop
        if n.type == "if_statement":
            cond = n.child_by_field_name("condition")
            if cond is not None and _txt(cond).strip() in ("True", "1"):
                if any(c.type == "break_statement" for c in _walk(n)):
                    key = (n.start_point[0],)
                    if key not in seen_break:
                        seen_break.add(key)
                        out.append({"file": rel, "line": n.start_point[0] + 1,
                                    "klass": "loop_breaks_first", "severity": "high",
                                    "message": "`if True: break` — an unconditional "
                                               "break, so the loop runs exactly once",
                                    "evidence": _line(n)})
        # --- abspath_for_join: os.path.abspath(...) or `x = os.path.abspath` ---
        if n.type in ("call", "attribute"):
            t = _txt(n)
            if "os.path.abspath" in t and n.type == "call":
                args = n.child_by_field_name("arguments")
                nargs = len([c for c in (args.named_children if args else [])])
                extra = (" with MULTIPLE args (abspath takes one) — this is a "
                         "join() replaced by abspath()" if nargs >= 2 else
                         " where join() may be intended")
                out.append({"file": rel, "line": n.start_point[0] + 1,
                            "klass": "abspath_for_join",
                            "severity": "high" if nargs >= 2 else "med",
                            "message": "os.path.abspath()" + extra,
                            "evidence": _line(n)})
        if n.type == "assignment":
            r = n.child_by_field_name("right")
            if r is not None and _txt(r).strip() == "os.path.abspath":
                out.append({"file": rel, "line": n.start_point[0] + 1,
                            "klass": "abspath_for_join", "severity": "high",
                            "message": "a join-alias is bound to os.path.abspath "
                                       "(`pjoin = os.path.abspath`) — every use joins "
                                       "wrong (returns an absolute root path)",
                            "evidence": _line(n)})
        # --- except_mismatch: `except ValueError` guarding OS work ---
        if n.type in ("except_clause",):
            head = _txt(n).split(":", 1)[0]
            if "ValueError" in head and not any(e in head for e in _OS_ERROR_TYPES):
                # look at the sibling try block's body for OS-ish calls
                block = n.parent
                blk_txt = _txt(block) if block is not None else ""
                if any(h in blk_txt for h in _OS_HINT_CALLS):
                    out.append({"file": rel, "line": n.start_point[0] + 1,
                                "klass": "except_mismatch", "severity": "high",
                                "message": "`except ValueError` guards OS/system "
                                           "calls — an OSError raised here escapes "
                                           "uncaught (should be OSError)",
                                "evidence": _line(n)})
    return out


def _exc_names(t) -> set:
    if t is None:
        return set()
    out = set()
    for n in ast.walk(t):
        if isinstance(n, ast.Name):
            out.add(n.id)
        elif isinstance(n, ast.Attribute):
            out.add(n.attr)
    return out


def _dotted(f) -> str:
    parts = []
    while isinstance(f, ast.Attribute):
        parts.append(f.attr)
        f = f.value
    if isinstance(f, ast.Name):
        parts.append(f.id)
    return ".".join(reversed(parts))


# --------------------------------------------------------------------------- #
# C matchers (tree-sitter)
# --------------------------------------------------------------------------- #
_C_LANGS = {"c", "cpp", "objc"}
_THRESHOLD_HINT = ("threshold", "limit", "max", "min", "bound", "usage",
                   "percent", "cpu", "mem", "free", "avail", "load", "capacity")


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


def _null_check_var(cond, want_op: str = "=="):
    """If `cond` is `X <op> NULL` / `X <op> 0` / `NULL <op> X` (unwrapping parens),
    return the pointer identifier X, else None. `want_op` is '==' or '!='."""
    c = cond
    while c is not None and "paren" in c.type:
        inner = [k for k in c.named_children]
        c = inner[0] if inner else None
    if c is None or c.type != "binary_expression":
        return None
    op = c.child_by_field_name("operator")
    if _txt(op) != want_op:
        return None
    left = c.child_by_field_name("left")
    right = c.child_by_field_name("right")
    if left is None or right is None:
        return None
    lt, rt = _txt(left).strip(), _txt(right).strip()
    if rt in ("NULL", "0") and left.type == "identifier":
        return lt
    if lt in ("NULL", "0") and right.type == "identifier":
        return rt
    return None


def _derefs_var(block, var: str) -> bool:
    """Does `block` dereference pointer `var` — `var->f`, `*var`, `var[i]`?"""
    for n in _walk(block):
        if n.type == "field_expression":
            arg = n.child_by_field_name("argument")
            op = n.child_by_field_name("operator")
            if arg is not None and _txt(arg).strip() == var and _txt(op) == "->":
                return True
        elif n.type == "pointer_expression":
            arg = n.child_by_field_name("argument")
            if arg is not None and _txt(arg).strip() == var and \
                    _txt(n).lstrip().startswith("*"):
                return True
        elif n.type == "subscript_expression":
            arg = n.child_by_field_name("argument")
            if arg is not None and _txt(arg).strip() == var:
                return True
    return False


def _scan_c(rel: str, src: str) -> List[Dict]:
    lang = _lang_of(rel)
    if lang not in _C_LANGS:
        return []
    try:
        root = _parser(lang).parse(src.encode("utf-8", "replace")).root_node
    except Exception:
        return []
    out: List[Dict] = []
    lines = src.splitlines()

    def _line(n) -> str:
        i = n.start_point[0]
        return lines[i].strip() if 0 <= i < len(lines) else ""

    for n in _walk(root):
        if n.type != "if_statement":
            continue
        cond = n.child_by_field_name("condition")
        conseq = n.child_by_field_name("consequence")
        # --- null_deref_flip: if (p == NULL) { ... p->x ... } ---
        var = _null_check_var(cond, "==") if cond is not None else None
        if var and conseq is not None and _derefs_var(conseq, var):
            out.append({"file": rel, "line": n.start_point[0] + 1,
                        "klass": "null_deref_flip", "severity": "high",
                        "message": f"`{var}` is dereferenced INSIDE the "
                                   f"`{var} == NULL` branch — flipped null check "
                                   f"(should be `!= NULL`)",
                        "evidence": _line(n)})
        # --- null_check_inverted: if (p != NULL) return NULL; / goto error ---
        #     errors out when the pointer is VALID and FALLS THROUGH to use it when
        #     it is NULL. The correct guard is `== NULL`. (Cleanup like
        #     `if (p != NULL) Py_DECREF(p)` is NOT this: its body is not an error-exit.)
        nvar = _null_check_var(cond, "!=") if cond is not None else None
        if (nvar and conseq is not None and _is_bare_error_exit(conseq)
                and _prev_assigns(n, nvar)):
            out.append({"file": rel, "line": n.start_point[0] + 1,
                        "klass": "null_check_inverted", "severity": "high",
                        "message": f"`if ({nvar} != NULL)` error-exits right after "
                                   f"`{nvar}` is assigned — errors when {nvar} is "
                                   f"VALID and falls through to USE it when NULL "
                                   f"(flipped allocation guard `==`→`!=`)",
                        "evidence": _line(n)})
    return out


def _prev_assigns(if_node, var: str) -> bool:
    """Is `var` assigned by one of the ~2 statements immediately before this if? A
    true inverted ALLOCATION guard sits right after `var = alloc(...)`; an error-
    handler remnant (`if (p != NULL) return NULL` after a goto-error label) does
    not, which is how we drop those false positives."""
    sib = if_node.prev_named_sibling
    hops = 0
    while sib is not None and hops < 2:
        hops += 1
        t = _txt(sib)
        if sib.type in ("expression_statement", "declaration") and \
                (var + " =" in t or var + "=" in t):
            return True
        if sib.type in ("expression_statement", "declaration"):
            sib = sib.prev_named_sibling
            continue
        break
    return False


def _is_bare_error_exit(conseq) -> bool:
    """True when the if-body is JUST an error exit: `return NULL;`/`return -1;` or a
    `goto <err>;` — with no cleanup (Py_DECREF/free) that would make a `!= NULL` body
    legitimate."""
    stmts = [c for c in conseq.named_children] if conseq.type in (
        "compound_statement",) else [conseq]
    if not stmts or len(stmts) > 1:
        return False
    s = stmts[0]
    t = _txt(s)
    if "DECREF" in t or "free" in t or "CLEAR" in t:
        return False
    if s.type == "goto_statement":
        return True
    if s.type == "return_statement":
        rv = t.replace("return", "").strip().strip(";").strip()
        return rv in ("NULL", "0", "-1", "")
    return False


# --------------------------------------------------------------------------- #
# inverted_compare — LOCALISE-ONLY (no deterministic verdict)
# --------------------------------------------------------------------------- #
def _scan_inverted_compare_candidates(rel: str, src: str) -> List[Dict]:
    """`<` vs `>` are both valid, so an inverted comparison CANNOT be proven without
    a reference. We only LOCALISE: comparisons that sit in a threshold/bounds context
    (the variable or a nearby word names cpu/mem/limit/usage...). These are handed to
    the model to JUDGE direction — never asserted as bugs here."""
    lang = _lang_of(rel)
    if lang not in _C_LANGS:
        return []
    try:
        root = _parser(lang).parse(src.encode("utf-8", "replace")).root_node
    except Exception:
        return []
    out: List[Dict] = []
    lines = src.splitlines()
    for n in _walk(root):
        if n.type == "binary_expression":
            op = n.child_by_field_name("operator")
            if _txt(op) in ("<", ">", "<=", ">="):
                seg = _txt(n).lower()
                if any(h in seg for h in _THRESHOLD_HINT):
                    i = n.start_point[0]
                    out.append({"file": rel, "line": i + 1,
                                "klass": "inverted_compare", "severity": "review",
                                "message": f"threshold comparison `{_txt(n)[:60]}` — "
                                           f"verify the operator direction (candidate "
                                           f"for an inverted `<`/`>`; needs judgment)",
                                "evidence": lines[i].strip() if i < len(lines) else ""})
    return out


# --------------------------------------------------------------------------- #
# public entry
# --------------------------------------------------------------------------- #
_CLASSES = {"loop_breaks_first", "except_mismatch", "abspath_for_join",
            "null_deref_flip", "null_check_inverted", "inverted_compare",
            "syntax_broken"}


def scan_source(rel: str, src: str, klasses: Optional[set] = None) -> List[Dict]:
    """All anti-pattern hits in one file. `klasses` restricts to a subset (what the
    LLM classified the symptom into); default = all."""
    want = klasses or _CLASSES
    out: List[Dict] = []
    if rel.endswith(".py"):
        out += [h for h in _scan_python(rel, src) if h["klass"] in want]
    else:
        out += [h for h in _scan_c(rel, src) if h["klass"] in want]
        if "inverted_compare" in want:
            out += _scan_inverted_compare_candidates(rel, src)
    return out


def find_antipatterns(root: str, files: Optional[List[str]] = None,
                      klasses: Optional[set] = None,
                      max_bytes: int = 600_000) -> List[Dict]:
    """Scan the repo (or a file allowlist) for the anti-pattern classes. Deterministic;
    the exact layer that renders a verdict where a vector can't."""
    root = os.path.abspath(root)
    hits: List[Dict] = []

    def _scan(rel: str, ap: str):
        try:
            if os.path.getsize(ap) > max_bytes:
                return
            src = open(ap, "r", encoding="utf-8", errors="replace").read()
        except Exception:
            return
        hits.extend(scan_source(rel, src, klasses))

    if files:
        for rel in files:
            _scan(rel.replace("\\", "/"), os.path.join(root, rel))
    else:
        try:
            from thinking.canonical_diff import _SKIP_WALK
        except Exception:
            _SKIP_WALK = {".git", "__pycache__", "node_modules"}
        for dp, dns, fns in os.walk(root):
            dns[:] = [d for d in dns if d not in _SKIP_WALK]
            for fn in sorted(fns):
                if not (fn.endswith(".py") or fn.endswith((".c", ".cc", ".cpp"))):
                    continue
                p = os.path.join(dp, fn)
                _scan(os.path.relpath(p, root).replace("\\", "/"), p)
    seen, uniq = set(), []
    for h in hits:
        k = (h["file"], h["line"], h["klass"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(h)
    logger.info(f"fingerprint: {len(uniq)} anti-pattern hit(s) across the scan.")
    return uniq
