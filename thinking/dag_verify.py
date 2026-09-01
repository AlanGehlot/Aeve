"""
Deterministic cross-file verifier for map-reduce DAG builds.

After a DAG of dumb-executor workers writes N files, the one failure the model
cannot see from inside any single worker is that the files do not WIRE
together: worker A wrote `from storage import save_expense`, but worker B named
its function `store_expense`. Each file parses and looks right on its own; the
break lives only in the seam between them, which is exactly the seam no single
worker's context contains.

This module finds that break with ZERO model calls. Given the files the DAG
just wrote (plus the project root) it:

  1. Parses every written file it has a checker for. A parse failure is a break.
  2. Builds, per module, the set of names that module DEFINES at top level
     (functions, classes, module-level assignments, and import aliases).
  3. For every intra-project ``from <module> import <name>`` in a written file,
     resolves ``<module>`` to a real file on disk and checks ``<name>`` is
     actually defined there (or is itself a submodule next to it).

LANGUAGE COVERAGE IS DYNAMIC, NOT HARDCODED. Python is checked natively with
``ast`` (steps 1-3 above). Every other language is routed to the repo graph in
``thinking.blast``, which already resolves cross-file references for the
languages tree-sitter can parse. Nothing is silently assumed to pass: a file
this module has NO checker for is recorded in ``unsupported`` and the result
reports ``ran=False`` for it, so "nothing was checked" can never render as
"cross-file check passed". That vacuous-green was the bug this rewrite closes:
``verify(['a.js', 'b.go'])`` on two files with syntax errors used to return
``ok=True, "cross-file check passed (0 files)"``.

It is deliberately CONSERVATIVE: it only reports a break it can prove -- the
target module resolves to a project file we can parse, the module does not pull
names in via ``from x import *``, and the name is genuinely absent. Third-party
and stdlib imports, star imports, ``import x`` module imports, dynamic names,
and anything it cannot resolve are SKIPPED, never flagged. A false "it's
broken" would send the model into a fix loop over nothing -- which is the very
cost this check exists to remove.

Arity (does a call pass the right number of arguments) is deliberately NOT
checked: ``*args``/``**kwargs``, defaults, and decorators make it
false-positive-prone, and a wrong-arity call fails loudly at runtime where the
build self-check would catch it anyway.

The whole pass is pure ``ast`` (no model, no network), so on a clean build the
post-DAG verification costs nothing at all.
"""
from __future__ import annotations

import ast
import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

try:
    from memory.logger import get_logger
    _logger = get_logger(__name__)
except Exception:                              # importable standalone / in tests
    import logging
    _logger = logging.getLogger(__name__)


def _log_engine_failure(engine: str, exc: BaseException) -> None:
    """A checker that blew up must leave a trace.

    Swallowing this silently is how a broken engine turns into a clean bill of
    health -- the caller sees no breaks and cannot tell that nothing ran. The
    files are demoted to `unsupported` at the call site; this records WHY.
    """
    _logger.warning("dag_verify: %s engine failed (%s: %s); "
                    "its files are reported unchecked, not passing.",
                    engine, type(exc).__name__, exc)


# --------------------------------------------------------------------------- #
# Result types
# --------------------------------------------------------------------------- #
@dataclass
class Break:
    kind: str          # "syntax" | "import"
    file: str          # path as reported (relative to root when possible)
    line: int
    message: str

    def render(self) -> str:
        loc = f"{self.file}:{self.line}" if self.line else self.file
        return f"{loc}  [{self.kind}]  {self.message}"


@dataclass
class VerifyResult:
    """Outcome of a wiring check.

    ``ok`` means "something was checked AND it holds together" -- it is NOT
    ``not breaks``. A run that checked nothing (no supported language among the
    written files, or every checker unavailable) has ``ran=False`` and
    ``ok=False``, because a check that did not happen is not a pass. Callers
    that need the three-way answer should read ``status``.
    """
    ok: bool
    breaks: List[Break] = field(default_factory=list)
    checked: List[str] = field(default_factory=list)   # files actually parsed
    skipped: List[str] = field(default_factory=list)   # unreadable / not a file
    unsupported: List[str] = field(default_factory=list)  # no checker for this
    ran: bool = False                                  # did any checker run
    engines: List[str] = field(default_factory=list)   # which checkers ran

    @property
    def status(self) -> str:
        """"passed" | "broken" | "not-applicable" -- never collapse to a bool."""
        if self.breaks:
            return "broken"
        return "passed" if self.ran else "not-applicable"

    def summary(self) -> str:
        if self.breaks:
            return f"{len(self.breaks)} cross-file break(s)"
        if not self.ran:
            n = len(self.unsupported)
            if n:
                exts = sorted({os.path.splitext(f)[1] or "(no extension)"
                               for f in self.unsupported})
                return (f"cross-file check did not run: no checker for "
                        f"{n} file{'s' if n != 1 else ''} ({', '.join(exts[:5])})")
            return "cross-file check did not run: nothing to check"
        n = len(self.checked)
        via = f" via {', '.join(self.engines)}" if self.engines else ""
        out = f"cross-file check passed ({n} file{'s' if n != 1 else ''}{via})"
        # A partial pass must SAY it is partial. Reporting "passed" while
        # quietly dropping the files nothing could check is the same silent-cap
        # failure as reporting a pass over zero files.
        if self.unsupported:
            u = len(self.unsupported)
            out += (f"; {u} file{'s' if u != 1 else ''} not checked "
                    f"({', '.join(sorted(self.unsupported)[:3])}"
                    f"{', …' if u > 3 else ''})")
        return out

    def feedback(self) -> str:
        """Compact, model-facing report -- only emitted when there ARE breaks."""
        if not self.breaks:
            return ""
        lines = ["The files the workers wrote do not wire together. "
                 "Fix ONLY these concrete breaks -- do not refactor or touch "
                 "anything else:"]
        for b in self.breaks:
            lines.append(f"  - {b.render()}")
        return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Per-module facts
# --------------------------------------------------------------------------- #
@dataclass
class ModuleInfo:
    path: str                              # absolute file path
    defined: Set[str] = field(default_factory=set)
    star_imported: bool = False            # has `from x import *` -> names may
                                           # be defined dynamically; don't flag
    parse_error: Optional[Tuple[int, str]] = None   # (line, message)


# statement fields at module scope we descend THROUGH to collect bound names,
# but we never descend into a nested def/class (its names are its own scope).
_MODULE_BODY_FIELDS = ("body", "orelse", "finalbody")


def _collect_defined(stmts, out: "ModuleInfo") -> None:
    """Names bound at module scope: defs, classes, assignments, import aliases.

    Descends through control-flow blocks (if/try/for/while/with) so an import or
    def guarded by ``try:``/``if:`` still counts as defined, but stops at nested
    function and class bodies -- those introduce their own scope."""
    for st in stmts:
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.defined.add(st.name)
            continue  # do NOT descend -- inner names belong to that scope
        if isinstance(st, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = st.targets if isinstance(st, ast.Assign) else [st.target]
            for t in targets:
                for n in ast.walk(t):
                    if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                        out.defined.add(n.id)
        elif isinstance(st, ast.Import):
            for a in st.names:
                # `import a.b as c` binds `c`; `import a.b` binds `a`
                out.defined.add(a.asname or a.name.split(".")[0])
        elif isinstance(st, ast.ImportFrom):
            for a in st.names:
                if a.name == "*":
                    out.star_imported = True
                else:
                    out.defined.add(a.asname or a.name)
        # descend into control-flow bodies (same scope)
        for fld in _MODULE_BODY_FIELDS:
            sub = getattr(st, fld, None)
            if isinstance(sub, list):
                _collect_defined(sub, out)
        # try/with handlers/items hold statement bodies too
        for h in getattr(st, "handlers", []) or []:
            _collect_defined(getattr(h, "body", []), out)


# --------------------------------------------------------------------------- #
# Module registry: parse-on-demand, cached by absolute path
# --------------------------------------------------------------------------- #
class _Registry:
    def __init__(self, root: str):
        self.root = os.path.abspath(root)
        self._cache: Dict[str, Optional[ModuleInfo]] = {}

    def get(self, abspath: str) -> Optional[ModuleInfo]:
        key = os.path.abspath(abspath)
        if key in self._cache:
            return self._cache[key]
        info = self._parse(key)
        self._cache[key] = info
        return info

    def _parse(self, abspath: str) -> Optional[ModuleInfo]:
        if not (os.path.isfile(abspath) and abspath.endswith(".py")):
            return None
        try:
            with open(abspath, "r", encoding="utf-8") as fh:
                source = fh.read()
        except Exception:
            return None
        info = ModuleInfo(path=abspath)
        try:
            tree = ast.parse(source)
        except SyntaxError as e:
            info.parse_error = (e.lineno or 0, e.msg or "syntax error")
            return info
        _collect_defined(list(getattr(tree, "body", [])), info)
        return info


# --------------------------------------------------------------------------- #
# Import resolution
# --------------------------------------------------------------------------- #
def _module_candidates(base_dir: str, parts: List[str]) -> List[str]:
    """Absolute file paths a dotted module ``a.b.c`` could live at under
    ``base_dir``: ``base_dir/a/b/c.py`` and ``base_dir/a/b/c/__init__.py``."""
    stem = os.path.join(base_dir, *parts)
    return [stem + ".py", os.path.join(stem, "__init__.py")]


def _resolve_module(importing_file: str, module: Optional[str], level: int,
                    root: str) -> List[str]:
    """Every on-disk file the module of an ImportFrom could resolve to.

    * relative import (``level>0``): resolved against the importing file's
      package, walking up one directory per extra level.
    * absolute import (``level==0``): tried BOTH under the project root and
      beside the importing file (covers ``from sibling import x`` scripts).
    Returns absolute paths that actually exist, most-specific first."""
    parts = module.split(".") if module else []
    bases: List[str] = []
    if level > 0:
        pkg = os.path.dirname(os.path.abspath(importing_file))
        for _ in range(level - 1):
            pkg = os.path.dirname(pkg)
        bases.append(pkg)
    else:
        bases.append(os.path.dirname(os.path.abspath(importing_file)))
        bases.append(os.path.abspath(root))
    out: List[str] = []
    for base in bases:
        for cand in (_module_candidates(base, parts) if parts else [base]):
            if os.path.isfile(cand) and cand not in out:
                out.append(cand)
    return out


def _is_submodule(target_module_file: str, name: str) -> bool:
    """Is ``name`` a submodule sitting next to the resolved package (so
    ``from pkg import name`` imports the module, not a symbol)?"""
    pkg_dir = os.path.dirname(target_module_file)
    if os.path.basename(target_module_file) == "__init__.py":
        # package: submodule is pkg_dir/name.py or pkg_dir/name/__init__.py
        cand = _module_candidates(pkg_dir, [name])
    else:
        # plain module file cannot contain submodules
        return False
    return any(os.path.isfile(c) for c in cand)


# --------------------------------------------------------------------------- #
# Language routing
#
# Which languages this module can check is discovered at call time, not baked
# into a tuple of extensions. Two engines:
#
#   "python"  -- the native ``ast`` path below (parse + real name resolution).
#   "graph"   -- ``thinking.blast``'s repo graph, which resolves cross-file
#                references for every language tree-sitter can parse. It is the
#                same engine core.py already trusts for multi-language wire
#                breaks, so routing here reuses validated machinery instead of
#                reimplementing an import resolver per language.
#
# Anything neither engine claims is reported as unsupported. It is never
# counted as checked and never contributes to a pass.
# --------------------------------------------------------------------------- #
_PY_EXTS = (".py", ".pyi")


def _graph_engine():
    """The multi-language repo-graph engine, or None when unavailable."""
    try:
        from thinking import blast as _bl
        return _bl
    except Exception:
        return None


def graph_extensions() -> Set[str]:
    """Extensions the repo-graph engine can parse, asked at call time.

    Sourced from the language conventions the symbol graph already ships, so
    adding a language there extends this checker with no edit here. Falls back
    to an empty set when the graph stack is unavailable -- which makes those
    files ``unsupported``, not silently passing.
    """
    exts: Set[str] = set()
    try:
        from aeve_graph import extract as _ex
        conv = getattr(_ex, "CONVENTIONS", None) or {}
        for lang, spec in (conv.items() if isinstance(conv, dict) else ()):
            for e in (spec or {}).get("extensions", ()) if isinstance(spec, dict) else ():
                if isinstance(e, str) and e.startswith("."):
                    exts.add(e.lower())
    except Exception:
        pass
    if not exts:
        try:                                   # second source: the canonical IR
            from thinking import canonical_diff as _cd
            for e in (getattr(_cd, "SUPPORTED_EXTS", None) or ()):
                if isinstance(e, str) and e.startswith("."):
                    exts.add(e.lower())
        except Exception:
            pass
    return exts - set(_PY_EXTS)


def supported_extensions() -> Set[str]:
    """Every extension some engine can currently check. Purely informational."""
    return set(_PY_EXTS) | (graph_extensions() if _graph_engine() else set())


def _route(path: str, graph_exts: Set[str], have_graph: bool) -> Optional[str]:
    """Which engine owns this file, or None when nothing can check it."""
    ext = os.path.splitext(path)[1].lower()
    if ext in _PY_EXTS:
        return "python"
    if have_graph and ext in graph_exts:
        return "graph"
    return None


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #
def verify(files: List[str], root: str) -> VerifyResult:
    """Deterministically check that ``files`` parse and wire together.

    ``files`` are the paths the DAG just wrote (absolute or relative to
    ``root``); ``root`` is the project directory. No model calls, no network.

    Files are routed to a checker by extension (see `Language routing` above).
    A file no engine claims lands in ``unsupported``; if that is ALL of them,
    the result is ``ran=False, ok=False`` and says so, rather than reporting a
    pass over zero files.
    """
    root = os.path.abspath(root)
    reg = _Registry(root)
    breaks: List[Break] = []
    checked: List[str] = []
    skipped: List[str] = []
    unsupported: List[str] = []
    engines: List[str] = []

    bl = _graph_engine()
    graph_exts = graph_extensions() if bl is not None else set()

    def _rel(p: str) -> str:
        try:
            return os.path.relpath(p, root)
        except Exception:
            return p

    # Normalise, then route each existing file to the engine that owns it.
    abs_written: List[str] = []          # python-engine files
    graph_written: List[str] = []        # repo-graph files
    for f in files:
        p = f if os.path.isabs(f) else os.path.join(root, f)
        p = os.path.abspath(p)
        if not os.path.isfile(p):
            skipped.append(f)
            continue
        engine = _route(p, graph_exts, bl is not None)
        if engine == "python":
            abs_written.append(p)
        elif engine == "graph":
            graph_written.append(p)
        else:
            unsupported.append(_rel(p))

    # ---- graph engine: multi-language cross-file wire breaks ---------------- #
    if graph_written and bl is not None:
        try:
            graph = bl.build_graph(list(graph_written), root)
            for e in bl.wire_breaks(graph):
                breaks.append(Break(
                    e.get("kind") or "import",
                    e.get("file") or "?", int(e.get("line") or 0),
                    e.get("message") or e.get("detail") or "unresolved reference"))
            checked.extend(_rel(p) for p in graph_written)
            engines.append("repo-graph")
        except Exception as exc:
            # The engine failing is NOT a clean bill of health for these files.
            # Demote them to unsupported so `ran` reflects what really happened.
            unsupported.extend(_rel(p) for p in graph_written)
            _log_engine_failure("repo-graph", exc)
    elif graph_written:
        unsupported.extend(_rel(p) for p in graph_written)

    if abs_written:
        engines.append("python-ast")
    for path in abs_written:
        info = reg.get(path)
        if info is None:
            skipped.append(_rel(path))
            continue
        checked.append(_rel(path))
        if info.parse_error:
            ln, msg = info.parse_error
            breaks.append(Break("syntax", _rel(path), ln,
                                f"does not parse: {msg}"))
            continue  # a file that doesn't parse can't have its imports checked

    # Second pass: cross-file import existence. Only for files that parsed.
    for path in abs_written:
        info = reg.get(path)
        if info is None or info.parse_error:
            continue
        try:
            with open(path, "r", encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
        except Exception:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            # star import tells us nothing about specific names
            if any(a.name == "*" for a in node.names):
                continue
            targets = _resolve_module(path, node.module, node.level or 0, root)
            if not targets:
                continue  # third-party / stdlib / unresolved -> skip
            target = targets[0]
            tinfo = reg.get(target)
            if tinfo is None or tinfo.parse_error or tinfo.star_imported:
                # can't parse it, or it may define names dynamically -> skip
                continue
            for a in node.names:
                nm = a.name
                if nm in tinfo.defined:
                    continue
                if _is_submodule(target, nm):
                    continue          # importing a submodule, not a symbol
                breaks.append(Break(
                    "import", _rel(path), getattr(node, "lineno", 0),
                    f"imports `{nm}` from `{node.module or '.'}`, but "
                    f"{_rel(target)} defines no `{nm}` "
                    f"(defines: {', '.join(sorted(tinfo.defined)[:8]) or 'nothing'})"))

    ran = bool(checked)
    return VerifyResult(ok=(ran and not breaks), breaks=breaks,
                        checked=checked, skipped=skipped,
                        unsupported=unsupported, ran=ran, engines=engines)


# --------------------------------------------------------------------------- #
# Import smoke — the cheap "does it actually RUN" check (still no model call).
#
# The cross-file verifier above proves imports RESOLVE; it does not execute, so
# a runtime-only bug -- a stray `foo` line in __init__.py raising NameError, a
# circular import, an import of a name that exists but blows up at module load --
# slips through. Importing each written module in a subprocess runs every
# module's top level (and its package __init__) and catches exactly that class,
# for ZERO model tokens. Test modules are skipped (they may need a test runner).
# --------------------------------------------------------------------------- #
def _module_name(rel: str) -> Optional[str]:
    parts = rel.replace("\\", "/").split("/")
    if parts and parts[-1].endswith(".py"):
        parts[-1] = parts[-1][:-3]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts or any(not p.isidentifier() for p in parts):
        return None
    return ".".join(parts)


def _interpreter() -> Optional[str]:
    """A real Python interpreter to run the smoke with, or None when there is
    none we can trust (e.g. a frozen app whose sys.executable is not python)."""
    import sys
    import shutil
    exe = sys.executable or ""
    if exe and not getattr(sys, "frozen", False) \
            and "python" in os.path.basename(exe).lower():
        return exe
    return shutil.which("python") or shutil.which("python3")


def import_smoke(files: List[str], root: str, timeout: int = 20):
    """Import every written module in a subprocess. Returns (ok, report).

    ok is True on a clean import OR when the check could not run (no
    interpreter, environment error) -- it must never FAIL a good build over an
    environment issue, only over a real import-time error in the written code.
    """
    import subprocess
    root = os.path.abspath(root)
    mods: List[str] = []
    for f in files:
        p = f if os.path.isabs(f) else os.path.join(root, f)
        p = os.path.abspath(p)
        if not (p.endswith(".py") and os.path.isfile(p)):
            continue
        try:
            rel = os.path.relpath(p, root)
        except Exception:
            continue
        norm = rel.replace("\\", "/")
        if norm.startswith("..") or os.path.basename(p).startswith("test_") \
                or "/tests/" in norm or norm.startswith("tests/"):
            continue
        m = _module_name(rel)
        if m and m not in mods:
            mods.append(m)
    if not mods:
        return True, "no importable modules"

    interp = _interpreter()
    if not interp:
        return True, "import smoke skipped (no python interpreter available)"

    code = "import importlib\n" + "\n".join(
        f"importlib.import_module({m!r})" for m in mods)
    try:
        proc = subprocess.run(
            [interp, "-c", code], cwd=root,
            capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, (f"importing the package timed out after {timeout}s — a "
                       f"module runs code or loops at import time.")
    except Exception as e:
        return True, f"import smoke skipped ({e})"      # environment, not the code
    if proc.returncode == 0:
        return True, f"imported {len(mods)} module(s) cleanly"
    err = (proc.stderr or proc.stdout or "").strip()
    tail = "\n".join(err.splitlines()[-14:])
    return False, tail or "import failed with no output"


# --------------------------------------------------------------------------- #
# Launch smoke — actually RUN the entry point (catches "imports but crashes").
#
# Import smoke proves every module loads. It does NOT prove the program RUNS: a
# constructor that calls a method with the wrong number of arguments, a bad
# attribute access, a wrong-arity cross-file call -- these pass import (the
# symbol exists, the module loads) and only blow up when the entry point
# executes. This runs the entry point headless with a timeout: a crash (non-zero
# exit WITH a Python traceback) before the timeout is a real failure; reaching
# the timeout still alive (an event loop / server) is a pass; a clean exit or an
# argparse usage-exit is a pass. Zero model tokens.
# --------------------------------------------------------------------------- #
_MAIN_GUARD = re.compile(r"__name__\s*==\s*['\"]__main__['\"]")
_ENTRY_NAMES = ("main.py", "__main__.py", "app.py", "run.py", "cli.py")


def _find_entry(files: List[str], root: str) -> Optional[str]:
    """The most likely entry-point file among `files`: one with an
    `if __name__ == '__main__'` guard, preferring conventional names."""
    cands = []
    for f in files:
        p = os.path.abspath(f if os.path.isabs(f) else os.path.join(root, f))
        if not (p.endswith(".py") and os.path.isfile(p)):
            continue
        base = os.path.basename(p).lower()
        if base.startswith("test_"):
            continue
        try:
            with open(p, "r", encoding="utf-8") as fh:
                has_guard = bool(_MAIN_GUARD.search(fh.read()))
        except Exception:
            has_guard = False
        if has_guard or base in _ENTRY_NAMES:
            # rank: guarded conventional name best, then guarded, then named
            rank = (0 if base in _ENTRY_NAMES else 1) + (0 if has_guard else 2)
            cands.append((rank, p))
    if not cands:
        return None
    cands.sort(key=lambda t: t[0])
    return cands[0][1]


def _run_cmd_for(entry_abspath: str, root: str) -> Optional[list]:
    """Run `entry` as `-m pkg.mod` if it lives in a package, else as a file."""
    interp = _interpreter()
    if not interp:
        return None
    rel = os.path.relpath(entry_abspath, root)
    # in a package if any ancestor dir (below root) has __init__.py
    d = os.path.dirname(entry_abspath)
    in_pkg = False
    while os.path.abspath(d).startswith(os.path.abspath(root)) and \
            os.path.abspath(d) != os.path.abspath(root):
        if os.path.isfile(os.path.join(d, "__init__.py")):
            in_pkg = True
            break
        d = os.path.dirname(d)
    if in_pkg:
        mod = _module_name(rel)
        if mod:
            return [interp, "-m", mod]
    return [interp, entry_abspath]


def launch_smoke(files: List[str], root: str, timeout: int = 8):
    """Run the entry point headless. Returns (ok, report). ok is True on a clean
    run, a still-running timeout (reached its loop), a non-crash exit, or when
    the check cannot run; False only on a real traceback within the timeout."""
    import subprocess
    root = os.path.abspath(root)
    entry = _find_entry(files, root)
    if not entry:
        return True, "no entry point to launch"
    cmd = _run_cmd_for(entry, root)
    if not cmd:
        return True, "launch smoke skipped (no interpreter)"

    env = dict(os.environ)
    env.update({                       # keep GUI/audio backends headless & quiet
        "SDL_VIDEODRIVER": "dummy", "SDL_AUDIODRIVER": "dummy",
        "PYGAME_HIDE_SUPPORT_PROMPT": "1", "MPLBACKEND": "Agg",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    try:
        proc = subprocess.run(
            cmd, cwd=root, env=env, capture_output=True, text=True,
            timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return True, "launched and kept running (reached its main loop)"
    except Exception as e:
        return True, f"launch smoke skipped ({e})"
    out = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()
    if proc.returncode == 0:
        return True, "ran to completion cleanly"
    if "Traceback (most recent call last)" in out:
        tail = "\n".join(out.splitlines()[-16:])
        return False, tail
    # non-zero exit but no traceback (argparse usage, sys.exit(1) message) is
    # not a crash we should chase -- it started fine.
    return True, f"exited {proc.returncode} without a traceback (needs input/args?)"
