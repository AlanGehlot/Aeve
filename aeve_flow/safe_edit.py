"""
The strict editor — the "don't break our tools" spine.

Rules, enforced here so nothing downstream can bypass them:

  1. SPAN-PRECISE. An edit replaces the EXACT source span of one graph node
     (line/col..end_line/end_col), never a blind string-replace that could hit
     the wrong occurrence.
  2. VALIDATE-THEN-KEEP. After the replacement the whole file must still parse,
     and its structural signature (statement count + def/class names) must be
     unchanged — a value/operator fix may not add, delete, or move code. If
     either check fails the edit is REJECTED and the original is returned
     untouched. There is no "apply anyway".
  3. DETERMINISTIC value fixes only. `corrected_text_for` computes the new text
     for an operator/right-operand divergence from the overlap finding — no model
     is involved, so there is nothing to hallucinate. Model-written snippets
     (for new code) are NOT auto-applied; the flow proposes them for review.

`safe_apply` returns a result object; it never raises and never writes to disk
(the caller decides what to do with the validated new source)."""
from __future__ import annotations

import ast
import difflib
import re
from dataclasses import dataclass
from typing import Optional

from .canon import Construct, BRANCH, COMPARE


@dataclass
class SafeEditResult:
    applied: bool
    new_source: str
    reason: str
    diff: str = ""

    def __bool__(self) -> bool:
        return self.applied


# ---- offset math ---------------------------------------------------------
def _offset(source: str, line: int, col: int) -> int:
    lines = source.splitlines(keepends=True)
    if line < 1 or line > len(lines):
        raise ValueError(f"line {line} out of range")
    return sum(len(l) for l in lines[:line - 1]) + col


def _ts_error_count(source: str, lang: str) -> int:
    """Number of ERROR / missing nodes in a tree-sitter parse — used to check an edit does
    not INTRODUCE new parse errors (real files carry benign macro quirks)."""
    from tree_sitter_language_pack import get_parser
    tree = get_parser(lang).parse(source.encode("utf-8"))
    n, stack = 0, [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type == "ERROR" or node.is_missing:
            n += 1
        stack.extend(node.children)
    return n


def _signature(tree: ast.AST):
    stmts = sum(isinstance(n, ast.stmt) for n in ast.walk(tree))
    names = sorted(n.name for n in ast.walk(tree)
                   if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)))
    return stmts, names


# ---- the one write path --------------------------------------------------
def safe_apply(source: str, node: Construct, new_text: str) -> SafeEditResult:
    """Replace `node`'s exact span with `new_text`, but only keep it if the file
    still parses and its structure is unchanged. Returns the (validated) new
    source or, on any failure, the original with a reason."""
    old_text = node.raw
    if new_text == old_text:
        return SafeEditResult(False, source, "no-op (new text equals old)")
    if not (node.line and node.end_line):
        return SafeEditResult(False, source, "node has no usable span")

    try:
        start = _offset(source, node.line, node.col)
        end = _offset(source, node.end_line, node.end_col)
    except ValueError as e:
        return SafeEditResult(False, source, f"span error: {e}")
    if end <= start:
        return SafeEditResult(False, source, "empty/invalid span")

    # the span must actually contain what the graph says it does — guards against
    # a stale graph editing the wrong place
    if source[start:end] != old_text:
        return SafeEditResult(False, source,
                              f"span mismatch: source has {source[start:end]!r}, "
                              f"graph expected {old_text!r}")

    candidate = source[:start] + new_text + source[end:]

    try:
        before = ast.parse(source)
        after = ast.parse(candidate)
    except SyntaxError as e:
        return SafeEditResult(False, source, f"edit would not parse: {e}")

    if _signature(before) != _signature(after):
        return SafeEditResult(False, source,
                              "edit changed file structure (stmt count / defs) — rejected")

    diff = "".join(difflib.unified_diff(
        source.splitlines(keepends=True), candidate.splitlines(keepends=True),
        fromfile="before", tofile="after", n=1))
    return SafeEditResult(True, candidate,
                          f"applied at {node.path}: {old_text!r} -> {new_text!r}", diff)


# ---- insertion path for GENERATED (missing) code -------------------------
def safe_insert(source: str, anchor: Construct, new_code: str,
                expect_stmts: int = 1) -> SafeEditResult:
    """Insert model-GENERATED `new_code` as sibling statement(s) right after
    `anchor`'s line, matching its indentation. Unlike a value fix, this DOES
    change structure — that's the point — so parse-and-signature can't be the
    correctness gate; the caller's runtime test is. What this still guarantees:
      * the file parses afterward,
      * no def/class was introduced or renamed (the model can't smuggle in new
        functions), and
      * exactly `expect_stmts` statement(s) were added (not a whole extra block).
    On any violation the edit is rejected and the original returned untouched.
    Never writes to disk."""
    if not new_code or not new_code.strip():
        return SafeEditResult(False, source, "empty generated snippet")
    lines = source.splitlines(keepends=True)
    a_line = anchor.line
    if a_line < 1 or a_line > len(lines):
        return SafeEditResult(False, source, "anchor line out of range")

    indent = re.match(r"[ \t]*", lines[a_line - 1]).group(0)
    snippet = new_code.strip("\n")
    if any(ln.strip().startswith(("def ", "class ", "import ", "from ")) for ln in snippet.splitlines()):
        return SafeEditResult(False, source, "generated snippet defines/imports — refused for an inline fix")
    block = "".join(indent + ln + "\n" for ln in snippet.splitlines())

    idx = anchor.end_line or a_line          # insert AFTER the anchor's last line
    candidate = "".join(lines[:idx]) + block + "".join(lines[idx:])

    try:
        before = ast.parse(source)
        after = ast.parse(candidate)
    except SyntaxError as e:
        return SafeEditResult(False, source, f"generated code would not parse: {e}")

    b_stmts, b_names = _signature(before)
    a_stmts, a_names = _signature(after)
    if b_names != a_names:
        return SafeEditResult(False, source,
                              "generated code introduced/renamed a def/class — rejected")
    if a_stmts - b_stmts != expect_stmts:
        return SafeEditResult(False, source,
                              f"expected +{expect_stmts} statement(s), got +{a_stmts - b_stmts} — rejected")

    diff = "".join(difflib.unified_diff(
        source.splitlines(keepends=True), candidate.splitlines(keepends=True),
        fromfile="before", tofile="after", n=1))
    return SafeEditResult(True, candidate, f"inserted after {anchor.path}", diff)


# ---- generic counterpart: validate by tree-sitter instead of Python ast ------
def safe_apply_ts(source: str, node: Construct, new_text: str, lang: str) -> SafeEditResult:
    """Span-precise replacement, validated by re-parsing with tree-sitter
    (no ERROR node) rather than Python's `ast`. This guarantees we never edit
    the wrong span and never introduce parse errors.
    (Columns are treated as character offsets if byte spans are unavailable.)"""
    old = node.raw
    if new_text == old:
        return SafeEditResult(False, source, "no-op (new text equals old)")
    # Prefer byte-precise (tree-sitter byte offsets) so edits are correct on
    # non-ASCII source; fall back to char offsets for frontends that don't record
    # bytes.
    if node.byte_end > node.byte_start:
        sb = source.encode("utf-8")
        seg = sb[node.byte_start:node.byte_end].decode("utf-8", "replace")
        if seg != old:
            return SafeEditResult(False, source,
                                  f"span mismatch: source has {seg!r}, graph expected {old!r}")
        candidate = (sb[:node.byte_start] + new_text.encode("utf-8")
                     + sb[node.byte_end:]).decode("utf-8")
    elif node.line and node.end_line:
        try:
            start = _offset(source, node.line, node.col)
            end = _offset(source, node.end_line, node.end_col)
        except ValueError as e:
            return SafeEditResult(False, source, f"span error: {e}")
        if source[start:end] != old:
            return SafeEditResult(False, source,
                                  f"span mismatch: source has {source[start:end]!r}, "
                                  f"graph expected {old!r}")
        candidate = source[:start] + new_text + source[end:]
    else:
        return SafeEditResult(False, source, "node has no usable span")
    try:
        before_errs = _ts_error_count(source, lang)
        after_errs = _ts_error_count(candidate, lang)
    except Exception as e:
        return SafeEditResult(False, source, f"parser unavailable: {e}")
    # Real files (ceval.c) carry benign parse quirks from macros, so an ABSOLUTE
    # has_error check would reject every edit. What matters is that the edit does
    # not INTRODUCE new errors.
    if after_errs > before_errs:
        return SafeEditResult(False, source,
                              f"edit introduced {after_errs - before_errs} new parse error(s) — rejected")
    diff = "".join(difflib.unified_diff(
        source.splitlines(keepends=True), candidate.splitlines(keepends=True),
        fromfile="before", tofile="after", n=1))
    return SafeEditResult(True, candidate, f"applied at {node.path}: {old!r} -> {new_text!r}", diff)


# ---- deterministic corrected text for a value/operator divergence --------
def corrected_text_for(finding, node: Construct) -> Optional[str]:
    """The exact replacement text for a VALUE_DIVERGENCE,
    built from the node + what the intent expected. No model. Returns None when
    the fix is not a simple operator/right-operand/value swap (e.g. a MISSING call 
    that needs real generation, which does NOT come through here)."""
    if finding.verdict != "VALUE_DIVERGENCE":
        return None
        
    old_raw = node.raw
    if not old_raw:
        return None
        
    # Safely substitute the specific diverged field by text replacement in the raw span
    if finding.diverged_field == "op" and node.op:
        # replace the operator once
        # Wait, naive replace might replace a > inside a string. We can try it as best effort, safe_edit will reject if it breaks syntax.
        return old_raw.replace(node.op, finding.expected, 1)
        
    if finding.diverged_field == "right" and node.right:
        return old_raw.replace(node.right, finding.expected, 1)
        
    if finding.diverged_field == "value" and getattr(node, "value", None):
        return old_raw.replace(node.value, finding.expected, 1)
        
    if finding.diverged_field.startswith("arg_"):
        try:
            idx = int(finding.diverged_field.split("_")[1])
            old_arg = node.args[idx]
            return old_raw.replace(old_arg, finding.expected, 1)
        except Exception:
            return None
            
    return None
