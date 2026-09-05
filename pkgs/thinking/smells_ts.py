"""
smells_ts.py -- LANGUAGE-AGNOSTIC bug-smell detection over tree-sitter.

`auditor._sig_pattern` only ever ran on Python (it uses the `ast` module), so
the deterministic pattern tier was blind on the other 80+ languages Aeve claims
to support -- C, C++, Go, Rust, Java, JS/TS, … A C repo's classic bugs (`if (x =
y)`, `if (a == a)`, `if (cond);`, dead code after `return`) got no deterministic
signal at all, leaving the whole audit to lean on the LLM.

This pass closes that gap with the SAME tree-sitter machinery `find_symbol` /
`aeve_read` / the CPG use, so it works for every language the parser pack ships.
It deliberately detects only a small, curated set of UNIVERSAL, high-precision
smells -- the ones that are a bug in essentially every C-family / curly-brace /
scripting language -- rather than trying to be a linter. Fusion upstream only
promotes a smell when another independent signal agrees, so precision matters
far more than recall here.

Detected (level -> auditor Signal weight):
  assign-in-condition   `if (x = y)`   -- almost always meant `==`         [hi]
  self-comparison       `a == a`       -- constant / typo'd operand        [hi]
  empty-control-body    `if (c);`      -- the `;` is the whole body        [hi]
  unreachable-code      stmt after return/break/continue/goto/throw        [hi]
  constant-if-condition `if (0)` / `if (true)`                             [lo]

Returns (line, level, message) triples, matching `_sig_pattern`'s shape so the
caller appends them as Signals with no special-casing.
"""
from __future__ import annotations

import os
from typing import List, Optional, Tuple

try:
    from memory.logger import get_logger
    logger = get_logger(__name__)
except Exception:
    import logging
    logger = logging.getLogger("smells_ts")


# file extension -> tree-sitter language name (the pack's canonical names).
_EXT_LANG = {
    ".c": "c", ".h": "c", ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp",
    ".hpp": "cpp", ".hxx": "cpp", ".java": "java", ".go": "go", ".rs": "rust",
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript",
    ".ts": "typescript", ".tsx": "tsx", ".cs": "c_sharp", ".php": "php",
    ".rb": "ruby", ".swift": "swift", ".kt": "kotlin", ".scala": "scala",
    ".m": "objc", ".mm": "objc", ".dart": "dart", ".lua": "lua",
    ".zig": "zig", ".d": "d",
}

#: languages where `x = y` is an expression that can sit in a condition slot
#: (so `if (x = y)` is the classic typo). Python/Ruby forbid it syntactically,
#: so the assign-in-condition check simply never matches there -- harmless.
_CMP_OPS = {"==", "!=", "<", ">", "<=", ">=", "===", "!==", "<>", "is", "eq", "ne"}
_TERMINATORS = ("return", "break", "continue", "goto", "throw")


def ts_lang_for(path: str) -> Optional[str]:
    """tree-sitter language for a path, or None if we don't cover it."""
    return _EXT_LANG.get(os.path.splitext(path)[1].lower())


def _txt(node, src: bytes) -> str:
    if node is None:
        return ""
    return src[node.start_byte:node.end_byte].decode("utf-8", "replace")


def _condition_of(stmt, src: bytes):
    """The condition expression of an if/while/for statement, unwrapping a
    parenthesized wrapper. Falls back to the first named child that isn't a body
    block -- keeps this language-agnostic (not every grammar has a 'condition'
    field)."""
    c = stmt.child_by_field_name("condition")
    if c is None:
        for ch in stmt.named_children:
            t = ch.type
            if any(k in t for k in ("block", "compound", "body", "statement",
                                    "suite", "consequence")):
                continue
            c = ch
            break
    # unwrap `( expr )`
    while c is not None and ("paren" in c.type or c.type == "condition_clause"):
        inner = [k for k in c.named_children]
        if not inner:
            break
        c = inner[0]
    return c


def _is_type(t: str, *keys: str) -> bool:
    return any(k in t for k in keys)


def _body_of(stmt):
    """The body/consequence node of an if/loop, if any."""
    for fld in ("consequence", "body"):
        b = stmt.child_by_field_name(fld)
        if b is not None:
            return b
    # last child that looks like a statement/block
    for c in reversed(stmt.named_children):
        if _is_type(c.type, "statement", "block", "compound", "body"):
            return c
    return None


def _empty_body(body, src: bytes) -> bool:
    """True when a control-flow body is just an empty statement `;` (a real bug:
    the guarded code is not actually guarded)."""
    if body is None:
        return False
    t = body.type
    if "empty" in t:                       # empty_statement
        return True
    # an expression_statement whose only real content is `;`
    if _is_type(t, "expression_statement") and not body.named_children:
        return True
    return False


def _self_compare(cond, src: bytes) -> Optional[Tuple[int, str]]:
    """If `cond` (or a comparison within it) is `X op X` for identical operands,
    return (line, message)."""
    stack = [cond]
    while stack:
        n = stack.pop()
        if n is None:
            continue
        if _is_type(n.type, "binary", "comparison", "relational"):
            op = n.child_by_field_name("operator")
            left = n.child_by_field_name("left")
            right = n.child_by_field_name("right")
            if op is not None and left is not None and right is not None:
                if _txt(op, src) in _CMP_OPS:
                    l, r = _txt(left, src).strip(), _txt(right, src).strip()
                    if l and l == r:
                        return (n.start_point[0] + 1,
                                f"self-comparison ({l} {_txt(op, src)} {r}) is "
                                "constant -- likely a typo for a different operand")
        for c in n.children:
            stack.append(c)
    return None


def _raw_condition(stmt):
    """The condition expression with EXACTLY ONE parenthesis layer removed -- the
    syntactic `(...)` of the if/while, and no more. Keeping the programmer's EXTRA
    parens is the whole point of the assign-in-condition check below."""
    c = stmt.child_by_field_name("condition")
    if c is None:
        for ch in stmt.named_children:
            if not _is_type(ch.type, "block", "compound", "body", "statement",
                            "suite", "consequence"):
                c = ch
                break
    if c is not None and "paren" in c.type:
        inner = [k for k in c.named_children]
        if inner:
            c = inner[0]
    return c


def _assign_in_cond(stmt, src: bytes) -> Optional[int]:
    """The classic `if (x = y)` typo -- and ONLY that. It is a bug ONLY when the
    condition is DIRECTLY a bare assignment. It is NOT a bug (it is the deliberate,
    idiomatic form) when the assignment is:
      * compared:  `while ((x = f()) != NULL)`   -- result is tested
      * doubly-parenthesised:  `if ((x = y))`     -- the extra parens signal intent
    Those are exactly how C programmers say 'yes, I meant =', and clang's
    -Wparentheses suppresses the warning for them. Flagging them floods every
    getmntent/getutxent/malloc-and-check loop as a false positive."""
    c = _raw_condition(stmt)
    if c is not None and "assignment" in c.type:
        op = c.child_by_field_name("operator")
        if op is None or _txt(op, src) == "=":     # plain assign, not == or +=
            return c.start_point[0] + 1
    return None


def _constant_cond(cond, src: bytes) -> bool:
    """`if (0)` / `if (1)` / `if (true)` / `if (false)` -- a literal condition."""
    if cond is None:
        return False
    t = cond.type
    if _is_type(t, "number", "integer", "true", "false", "boolean_literal",
                "bool_literal"):
        return True
    raw = _txt(cond, src).strip().lower()
    return raw in {"0", "1", "true", "false"}


def _unreachable(block, src: bytes) -> List[Tuple[int, str]]:
    """Statements immediately after an unconditional return/break/continue/goto/
    throw in the same block -- dead code."""
    out: List[Tuple[int, str]] = []
    kids = [c for c in block.named_children
            if _is_type(c.type, "statement", "declaration", "expression")]
    for i, st in enumerate(kids[:-1]):
        base = st.type.split("_")[0]
        if any(st.type.startswith(term) or base == term for term in _TERMINATORS):
            nxt = kids[i + 1]
            # A jump TARGET after a break/return isn't dead code: a `case`/`default`
            # label ends the switch section (break exits, the next case is reached
            # by the switch), and a goto label can be jumped to. Skipping these is
            # what stops every switch statement from flooding false positives.
            if _is_type(nxt.type, "comment", "label", "case", "default"):
                continue
            out.append((nxt.start_point[0] + 1,
                        f"unreachable code after {base}"))
    return out


def ts_smells(path: str, src: str) -> List[Tuple[int, str, str]]:
    """(line, level, message) smells for one file, in any tree-sitter language.
    Empty list when the language is unsupported or the parse fails."""
    lang = ts_lang_for(path)
    if not lang:
        return []
    try:
        from tree_sitter_language_pack import get_parser
        parser = get_parser(lang)
    except Exception as e:
        logger.debug(f"ts_smells: no parser for {lang}: {e}")
        return []
    try:
        srcb = src.encode("utf-8", "replace")
        root = parser.parse(srcb).root_node
    except Exception as e:
        logger.debug(f"ts_smells: parse failed for {path}: {e}")
        return []

    out: List[Tuple[int, str, str]] = []
    seen = set()

    def _push(line: int, level: str, msg: str):
        key = (line, msg)
        if line and key not in seen:
            seen.add(key)
            out.append((line, level, msg))

    # single DFS over the whole tree
    stack = [root]
    while stack:
        n = stack.pop()
        t = n.type

        is_if = _is_type(t, "if_statement", "if_expression") or \
            (t.startswith("if") and _is_type(t, "statement", "expression"))
        is_loop = _is_type(t, "while_statement", "for_statement",
                           "while_expression", "for_expression", "do_statement") or \
            (_is_type(t, "while", "for") and _is_type(t, "statement", "expression"))
        is_block = _is_type(t, "block", "compound_statement", "statement_block",
                            "suite")

        if is_if or is_loop:
            a = _assign_in_cond(n, srcb)
            if a:
                _push(a, "pattern_hi",
                      "assignment inside a condition -- did you mean `==`? "
                      "(`=` assigns and tests the assigned value)")
            cond = _condition_of(n, srcb)
            if cond is not None:
                sc = _self_compare(cond, srcb)
                if sc:
                    _push(sc[0], "pattern_hi", sc[1])
                if is_if and _constant_cond(cond, srcb):
                    _push(cond.start_point[0] + 1, "pattern_lo",
                          "constant condition -- the branch is always/never taken")
            body = _body_of(n)
            if _empty_body(body, srcb):
                _push(body.start_point[0] + 1, "pattern_hi",
                      "empty body after a control statement -- the `;` is the "
                      "whole body, so nothing is actually guarded/looped")

        if is_block:
            for ln, msg in _unreachable(n, srcb):
                _push(ln, "pattern_hi", msg)

        for c in n.children:
            stack.append(c)

    return out
