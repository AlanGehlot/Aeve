"""
Dual STATIC gate: the language's real type-checker (authority) + a structural
ast check (fallback), combined so neither's blind spot ships a bug.

- Semantic gate -- `check_syntax()` runs the file's own checker (pyright / tsc /
  rustc / g++ / ...). When it runs it is AUTHORITATIVE: it catches signature,
  type, undefined-name and unresolved-import errors, MULTI-LANGUAGE, for zero
  API money (a local process). Its only cost is a local toolchain being present.
- Structural gate -- `dag_verify` (imports resolve) + `sigcheck` (call
  signatures) via `ast`. No toolchain needed, but Python-only and shallower.

Combine = authority + fallback, NOT a naive union:
  * every semantic error is kept;
  * a structural error is kept ONLY for a file the semantic checker did not
    vouch clean -- so the type checker wins where it spoke, and the structural
    gate fills the silence (a missing toolchain, a file the checker skipped).

Returns one unified error list for the tiered fixer. Zero model tokens.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

_LANG_BY_EXT = {
    ".py": "python", ".js": "javascript", ".jsx": "javascript",
    ".ts": "typescript", ".tsx": "typescript", ".go": "go", ".rs": "rust",
    ".java": "java", ".c": "c", ".h": "c", ".cpp": "cpp", ".cc": "cpp",
    ".hpp": "cpp", ".rb": "ruby", ".php": "php", ".cs": "csharp",
    ".swift": "swift", ".kt": "kotlin", ".scala": "scala", ".sh": "bash",
}


def _lang_of(path: str) -> str:
    return _LANG_BY_EXT.get(os.path.splitext(path)[1].lower(), "")


@dataclass
class DualResult:
    ok: bool
    errors: List[Dict] = field(default_factory=list)   # {file, line, message}
    semantic_files: int = 0
    note: str = ""
    vouched: List[str] = field(default_factory=list)    # files a real checker passed

    def feedback(self) -> str:
        lines = ["The build has these errors. Fix ONLY what each points at; do "
                 "not refactor or touch anything else:"]
        for e in self.errors:
            loc = f"{e['file']}:{e['line']}" if e.get("line") else e["file"]
            lines.append(f"  - {loc}  {e['message']}")
        return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Parse the (string) output of thinking.lsp_client.check_syntax
# --------------------------------------------------------------------------- #
_PYRIGHT_LINE = re.compile(r"\[Line (\d+)\]\s*\[[^\]]*\]\s*(.+)")
#: file(line,col): ... (tsc) OR file:line:col: ... (gcc/rustc/etc.)
_FILELINE = re.compile(r"[(:](\d+)[,:]\d+[)]?:?\s*(?:error|warning)?[: ]?\s*(.*)")


def _classify(output: str) -> Tuple[bool, bool, List[Tuple[int, str]]]:
    """(ran_authoritatively, clean, [(line, message)]).

    ran_authoritatively = a TYPE/COMPILE checker actually ran (pyright with
    results, tsc, or a delegated real compiler) -- so its verdict can be trusted
    to suppress the structural gate. A syntax-only fallback (py_compile) or a
    missing tool does NOT count, so the structural gate still applies there."""
    o = output or ""
    low = o.lower()

    # toolchain unavailable / only a weak syntax fallback -> not authoritative
    if ("pyright is missing" in low or "command not found" in low
            or "could not syntax-check" in low or "not supported" in low):
        clean = "no basic syntax errors" in low
        return False, clean, []

    # clean, from a real checker
    if "clean compilation" in low or "clean compile via" in low \
            or "no blocking syntax errors" in low:
        return True, True, []

    errs: List[Tuple[int, str]] = []
    # pyright "Found N issues:" block
    if o.lstrip().lower().startswith("found ") and "issue" in low:
        for m in _PYRIGHT_LINE.finditer(o):
            errs.append((int(m.group(1)), m.group(2).strip()[:200]))
        return True, not errs, errs

    # tsc / delegated-compiler error dumps
    if ("typescript/javascript errors" in low or "syntax/compile errors" in low
            or low.startswith("syntax error")):
        for line in o.splitlines():
            m = _FILELINE.search(line)
            if m:
                errs.append((int(m.group(1)), (m.group(2) or line).strip()[:200]))
        if not errs:
            # a real error with no parseable location -> file-level (line 0)
            errs.append((0, o.strip().splitlines()[-1][:200] if o.strip() else "error"))
        # py_compile "Syntax Error" is syntax-only -> not authoritative
        authoritative = "syntax error" not in low or "compile errors" in low
        return authoritative, False, errs

    return False, False, []          # unrecognised -> treat as "did not run"


# --------------------------------------------------------------------------- #
# The dual gate
# --------------------------------------------------------------------------- #
def static_check(files: List[str], root: str) -> DualResult:
    root = os.path.abspath(root)
    abs_src = []
    for f in files:
        p = os.path.abspath(f if os.path.isabs(f) else os.path.join(root, f))
        if os.path.isfile(p) and _lang_of(p):
            abs_src.append(p)

    def rel(p):
        try:
            return os.path.relpath(p, root)
        except Exception:
            return p

    # ---- semantic gate (the real checker per file) ----------------------- #
    semantic_errors: List[Dict] = []
    vouched_clean: set = set()       # files a real checker ran on and found clean
    n_semantic = 0
    try:
        from thinking.lsp_client import check_syntax
    except Exception:
        check_syntax = None
    if check_syntax is not None:
        for p in abs_src:
            try:
                out = check_syntax(p, _lang_of(p))
            except Exception:
                continue
            ran, clean, errs = _classify(str(out))
            if ran:
                n_semantic += 1
                if clean:
                    vouched_clean.add(p)
                for ln, msg in errs:
                    semantic_errors.append({"file": rel(p), "line": ln,
                                            "message": msg})

    # ---- structural gate (ast: imports resolve + signatures match) ------- #
    structural_errors: List[Dict] = []
    try:
        from thinking import dag_verify as _dv
        vres = _dv.verify(list(files), root)
        for b in vres.breaks:
            structural_errors.append({"file": b.file, "line": b.line,
                                      "message": b.message})
    except Exception:
        pass
    try:
        from thinking import sigcheck as _sc
        sres = _sc.check(list(files), root)
        for b in sres.breaks:
            structural_errors.append({"file": b.file, "line": b.line,
                                      "message": b.message})
    except Exception:
        pass

    # ---- combine: authority + fallback ----------------------------------- #
    combined: List[Dict] = list(semantic_errors)
    vouched_rel = {rel(p) for p in vouched_clean}
    for e in structural_errors:
        if e["file"] in vouched_rel:
            continue                 # the type checker vouched this file -> trust it
        combined.append(e)

    # dedupe on (file, line, first 40 chars of message)
    seen, out = set(), []
    for e in combined:
        key = (e["file"], e.get("line", 0), (e.get("message") or "")[:40])
        if key in seen:
            continue
        seen.add(key)
        out.append(e)

    note = (f"{n_semantic} file(s) type-checked, "
            f"{len(out)} issue(s)" if not out or n_semantic
            else f"{len(out)} issue(s)")
    return DualResult(ok=not out, errors=out, semantic_files=n_semantic,
                      note=note, vouched=sorted(vouched_rel))
