"""
scope_guard.py -- stop a "just make it work" request from SILENTLY replacing an
existing implementation instead of repairing it.

The failure this prevents (real, observed): given a broken C-extension library
(ultrajson -- its core is `src/ujson/*.c`) and a vague "I can't even install it,
Python screams and dies, just make it work properly", the DAG builder decided
the C-extension was a lost cause and wrote a brand-new PURE-PYTHON
`decoder.py`/`encoder.py`/`stream.py` from scratch -- throwing the real library
in the trash and silently changing what the project fundamentally IS. The
completion checker even flagged it afterwards ("no evidence the reported issues
were fixed"), but only after the rewrite had happened.

This guard runs BEFORE the build executes. If a fix-style request would create a
PARALLEL / REPLACEMENT implementation -- a language port (compiled core -> new
interpreted files), or a pile of brand-new files that edit NONE of the existing
source -- it halts and asks the user to choose: debug the existing thing in
place, or EXPLICITLY authorize a reimplementation (and in what language). A
load-bearing architectural decision should never be made silently off a vague
prompt.

Deterministic, zero model tokens. Conservative by construction: it only fires on
a repair-intent request against a project that ALREADY has substantial source,
and never on a greenfield build or when the user explicitly asked to rewrite.
"""
from __future__ import annotations

import os
import re
from collections import Counter
from typing import Dict, List, Optional

from memory.logger import get_logger

logger = get_logger(__name__)

_SKIP_DIRS = {"__pycache__", ".git", ".venv", "venv", "node_modules", ".aeve",
              ".pytest_cache", "dist", "build", ".mypy_cache", ".idea", ".tox",
              "site-packages", "vendor", "third_party", ".eggs"}

#: a compiled / systems language -- rewriting one of these as an interpreted
#: script is a fundamental change of what the project is, not a fix.
_COMPILED = {".c", ".h", ".cpp", ".cc", ".cxx", ".hpp", ".hh", ".rs", ".go",
             ".java", ".kt", ".kts", ".swift", ".m", ".mm", ".cs", ".zig",
             ".cu", ".cuh", ".f", ".f90"}
_INTERPRETED = {".py", ".js", ".jsx", ".ts", ".tsx", ".rb", ".php", ".lua",
                ".pl", ".sh"}
_SRC = _COMPILED | _INTERPRETED

#: files that betray a compiled build even if the sources are few / vendored.
_EXT_MANIFESTS = {"cargo.toml", "cmakelists.txt", "makefile", "binding.gyp",
                  "meson.build", "build.zig", "go.mod"}

#: the request wants an EXISTING thing repaired (keep it, make it work).
_FIX_INTENT = re.compile(
    r"\b(fix|repair|make it work|get it (?:to )?work|doesn'?t work|does not work|"
    r"not working|won'?t (?:install|build|run|compile)|can'?t (?:install|build|"
    r"run|compile|use)|broken|it'?s? broke|crash(?:es|ing)?|error|fails?|"
    r"failing|screams? and dies|freezes?|hangs?|leak)\b", re.I)

#: the user EXPLICITLY authorised a rewrite/port -> the guard stands down.
_OPT_IN = re.compile(
    r"\b(rewrite|re-?write|reimplement|re-?implement|port(?:ed|ing)?|"
    r"from scratch|rebuild from|replace it with|in pure python|as pure python|"
    r"in python instead|new implementation|greenfield|start over|"
    r"scrap it|redo it|convert (?:it )?to)\b", re.I)

#: a NEGATED rewrite ("do NOT rewrite this in pure Python", "without rewriting",
#: "instead of a rewrite"). This is the OPPOSITE of an opt-in -- an explicit
#: fix-in-place constraint -- so it must never let the guard stand down. The
#: rewrite verb must follow the negation within a few words, so "don't just
#: patch it, rewrite it" (negation on "patch") is NOT caught.
_NEG_REWRITE = re.compile(
    r"\b(do\s*not|don'?t|dont|never|without|instead of|no)\s+"
    r"(?:\w+\s+){0,3}?"
    r"(re-?writ|reimplement|re-?implement|port\b|replac|redo|rebuild|"
    r"convert|pure python|scratch)", re.I)


def is_fix_intent(task: str) -> bool:
    return bool(_FIX_INTENT.search(task or ""))


def has_existing_source(root: str, minimum: int = 3) -> bool:
    """True if the workspace already holds a real codebase (>= `minimum` source
    files). Used to tell a REPAIR of existing code apart from a greenfield build."""
    n = 0
    root = os.path.abspath(root or ".")
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in _SKIP_DIRS]
        for f in fns:
            if os.path.splitext(f)[1].lower() in _SRC:
                n += 1
                if n >= minimum:
                    return True
    return False


def is_fix_existing(task: str, root: str) -> bool:
    """A repair request against a project that already exists -- should be fixed
    with targeted edits, NOT routed to the greenfield whole-file DAG builder."""
    if "force it to use dag system" in (task or "").lower() or "force dag" in (task or "").lower():
        return False
    return (is_fix_intent(task) and not has_opt_in(task)
            and has_existing_source(root))


def has_opt_in(task: str) -> bool:
    """True only if the user EXPLICITLY asked for a rewrite. A negated rewrite
    ('do NOT rewrite') is a fix-in-place constraint, never an opt-in."""
    t = task or ""
    if _NEG_REWRITE.search(t):
        return False
    return bool(_OPT_IN.search(t))


def _norm(rel: str) -> str:
    return (rel or "").replace("\\", "/").strip().lstrip("./")


def _ext(rel: str) -> str:
    return os.path.splitext(rel)[1].lower()


def _scan(root: str) -> Dict[str, str]:
    """{relpath: ext} for existing source files under root (skipping caches)."""
    out: Dict[str, str] = {}
    root = os.path.abspath(root)
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in _SKIP_DIRS]
        for f in fns:
            e = os.path.splitext(f)[1].lower()
            if e in _SRC:
                out[_norm(os.path.relpath(os.path.join(dp, f), root))] = e
    return out


def _has_compiled_core(root: str, existing: Dict[str, str]) -> bool:
    """The project's real implementation is (partly) a compiled/native one."""
    if any(e in _COMPILED for e in existing.values()):
        return True
    root = os.path.abspath(root)
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in _SKIP_DIRS]
        for f in fns:
            low = f.lower()
            if low in _EXT_MANIFESTS or low.endswith(".pyx"):
                return True
            if low == "setup.py":
                try:
                    with open(os.path.join(dp, f), "r", encoding="utf-8",
                              errors="replace") as fh:
                        txt = fh.read()
                    if "ext_modules" in txt or "Extension(" in txt \
                            or "CFFI" in txt or "cffi" in txt:
                        return True
                except Exception:
                    pass
    return False


def _stem(rel: str) -> str:
    return os.path.splitext(os.path.basename(rel))[0].lower().rstrip("s")


def assess(root: str, targets: List[str], task: str) -> Optional[str]:
    """Return a scope-confirmation message if executing this build would silently
    REPLACE the existing implementation, else None (build proceeds unchanged).

    Fires only when ALL hold:
      * the request reads as a REPAIR ("make it work"), not an explicit rewrite;
      * the project ALREADY contains substantial source (not greenfield);
      * the plan would create a parallel/replacement implementation:
          PORT     compiled/native core exists, plan writes >=2 NEW interpreted
                   files and edits NONE of the existing source; or
          REPLACE  plan writes >=3 NEW files editing NONE of the existing source,
                   and their module names mirror existing modules (a rewrite of
                   the same thing, beside the original).
    """
    if not targets or not is_fix_intent(task) or has_opt_in(task):
        return None
    existing = _scan(root)
    if len(existing) < 3:                    # greenfield / trivial -> not a replace
        return None

    tset = {_norm(t) for t in targets if t}
    eset = set(existing)
    edited = tset & eset
    new = tset - eset
    if edited or len(new) < 2:               # it's editing real files -> fine
        return None

    new_interp = [t for t in new if _ext(t) in _INTERPRETED]
    compiled_core = _has_compiled_core(root, existing)

    port = compiled_core and len(new_interp) >= 2
    existing_stems = {_stem(r) for r in existing}
    mirrored = [t for t in new if _stem(t) in existing_stems]
    replace = len(new) >= 3 and (compiled_core or len(mirrored) >= 2)

    if not (port or replace):
        return None

    return _replace_message(existing, new, compiled_core)


def _existing_dirs(root: str, cap: int = 4000) -> List[str]:
    out: List[str] = []
    root = os.path.abspath(root)
    for dp, dns, _fns in os.walk(root):
        dns[:] = [d for d in dns if d not in _SKIP_DIRS]
        rel = os.path.relpath(dp, root).replace("\\", "/")
        out.append("." if rel == "." else rel)
        if len(out) >= cap:
            break
    return out


def phantom_targets(root: str, targets: List[str], task: str,
                    resolver=None) -> Optional[str]:
    """Return a message if a FIX request's build would write into directories
    that DON'T EXIST — i.e. it is about to fabricate a phantom tree and
    hallucinate files into it, instead of editing the real code. This is the
    honest "no such directory" the writer never gave: `aeve_write` blindly
    `os.makedirs`, so a wrong path silently conjures an empty tree.

    Fires only for a repair-intent request (not greenfield, not an explicit
    rewrite) and only when a SUBSTANTIAL share of the targets land in
    non-existent directories — one stray new file in a real dir is fine. Each
    ghost is reported with the closest REAL directory as a suggestion.
    `resolver` maps a target to its absolute path exactly as the writer will
    (so the workspace-root-prefix collapse is accounted for)."""
    import difflib
    if not targets or not is_fix_intent(task) or has_opt_in(task):
        return None
    root = os.path.abspath(root)
    existing = _existing_dirs(root)
    existing_set = set(existing)
    ghosts = []
    for t in targets:
        try:
            abs_t = resolver(t) if resolver else os.path.join(root, _norm(t))
        except Exception:
            abs_t = os.path.join(root, _norm(t))
        parent = os.path.dirname(abs_t)
        rel_parent = os.path.relpath(parent, root).replace("\\", "/")
        if rel_parent in existing_set or os.path.isdir(parent):
            continue
        near = difflib.get_close_matches(rel_parent, existing, n=1, cutoff=0.4)
        ghosts.append((_norm(t), rel_parent, near[0] if near else None))
    # need a real cluster of ghosts (the plan is fabricating), not one new file
    if len(ghosts) < max(2, (len(targets) + 1) // 2):
        return None
    lines = []
    for tgt, parent, near in ghosts[:10]:
        hint = f"  → did you mean `{near}`?" if near else ""
        lines.append(f"- `{tgt}` — directory `{parent}` does not exist{hint}")
    body = "\n".join(lines)
    return (
        "**These paths don't exist — I won't fabricate them.**\n\n"
        f"You asked me to fix the existing project, but {len(ghosts)} of the "
        f"planned files would be written into directories that aren't there. "
        "Writing them would silently create an empty tree and hallucinate new "
        "files into it (which is exactly what produced the phantom "
        "`…/test3/test3/…` copy last time), so I stopped instead:\n\n"
        f"{body}\n\n"
        "Tell me the real location (or paste the correct path), and I'll edit "
        "the actual files. If these genuinely are new files you want created, "
        "say so and I'll create them.\n\n"
        "_Nothing was written._")


def _replace_message(existing: Dict[str, str], new, compiled_core: bool) -> str:
    kind = ("compiled/native" if compiled_core else "existing")
    langs = Counter(e for e in existing.values())
    core_desc = ", ".join(f"{n} {e}" for e, n in langs.most_common(4))
    new_list = ", ".join(sorted(new)[:8]) + (" …" if len(new) > 8 else "")
    return (
        "**Hold on — this would replace the project, not fix it.**\n\n"
        f"You asked me to make the existing project work, but the plan I derived "
        f"would create {len(new)} brand-new file(s) ({new_list}) and edit **none** "
        f"of the current source. This project's implementation is {kind} "
        f"({core_desc}), so building those files means quietly **throwing away the "
        f"real implementation and reimplementing it from scratch** — a big "
        f"architectural decision I shouldn't make off a 'just make it work' prompt.\n\n"
        "How do you want me to proceed?\n\n"
        "- **Debug it in place** — keep the current implementation and fix the "
        "actual install/build/runtime errors (reply e.g. \"debug the existing "
        "code in place\").\n"
        "- **Reimplement it** — if you do want a fresh implementation, say so "
        "explicitly and name the language (e.g. \"reimplement it in pure "
        "Python\"), and I'll go ahead.\n\n"
        "_I stopped before writing anything, so nothing has changed yet._")


def guard(root: str, targets: List[str], task: str, resolver=None) -> Optional[str]:
    """One entry for the pre-build check. Returns a halt message, or None to
    proceed. Order matters: catch WRONG paths (fabricating a phantom tree)
    before the WHOLE-implementation replacement check."""
    return (phantom_targets(root, targets, task, resolver=resolver)
            or assess(root, targets, task))
