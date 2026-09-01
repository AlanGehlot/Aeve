"""
auditor.py -- whole-repo audit-and-fix, built as a FUSION LAYER over the
verification primitives Aeve already has, not a reimplementation.

Two ideas Alan asked for, one module:

  COMBINE  chain the primitives for PRECISION. For every candidate site we
           LOCATE it, then ENRICH it by chaining find_symbol / defined_in /
           class_info + a block read, so the judge (and any downstream fixer)
           sees the definition site, the real available API, and the blast
           radius -- never just a bare line number.

  MIX      fuse the concepts into ONE `find_bugs` tool. Several INDEPENDENT
           signal detectors each vote on a location; a Finding's confidence is
           the FUSION of the signals that AGREE there. A lone weak pattern ->
           low confidence. A type error + a graph seam + a reachable hot path
           all pointing at the same line -> high confidence. Agreement is the
           signal, and that is the thing no single tool can give you.

Pipeline:  LOCATE -> ENRICH -> JUDGE(fuse[/llm]) -> (optional) FIX -> re-verify

Signals (each cheap, deterministic, blind to the others):
  type     dualgate.static_check      real toolchain type/compile errors
  seam     repo_graph.resolve_calls   cross-file wire breaks (import/attr/
                                       undefined-call mismatches)
  wire     blast.wire_breaks          signature / param wire breaks
  pattern  AST bug smells             mutable default, bare except, `== None`,
                                       `is <literal>`, assert-tuple, unreachable,
                                       self-compare, return-in-finally, ...
  reach    reachability boost         is the site on an import path from an
                                       entry point (find_references / imports)

The LLM judge is OPTIONAL. Given a model it confirms/rejects the top ENRICHED
candidates ("median LLM" mode). With no model it degrades to the pure
deterministic fusion -- which is exactly what runs in a local/offline setup.
"""
from __future__ import annotations

import ast
import asyncio
import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from memory.logger import get_logger

logger = get_logger(__name__)


def _ui(method: str, *args) -> None:
    """Best-effort live UI event (same stream the tool markers use), so the user
    sees per-agent progress instead of a silent spinner. No-op if unavailable."""
    try:
        from memory.ui_stream import stream_logger as _sl
        getattr(_sl, method)(*args)
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# Config: file discovery (shared shape with reviewer.collect_source)
# --------------------------------------------------------------------------- #
_SRC_EXT = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java", ".c", ".h",
    ".cpp", ".hpp", ".cc", ".rb", ".php", ".cs", ".swift", ".kt", ".scala",
    ".sh", ".lua", ".dart",
}
_SKIP_DIRS = {"__pycache__", ".git", ".venv", "venv", "node_modules", ".aeve",
              ".pytest_cache", "dist", "build", ".mypy_cache", ".idea",
              ".tox", "site-packages", "vendor", "third_party", "third-party",
              "thirdparty", "deps", "_deps", ".deps", "external", "externals",
              "extern", "subprojects", "bundled", ".git"}
_ENTRY = {"main.py", "__main__.py", "cli.py", "app.py", "server.py", "core.py",
          "index.js", "index.ts", "run.py", "manage.py", "__init__.py"}


def collect_source(root: str, max_files: int = 800,
                   max_bytes: int = 200_000) -> Dict[str, str]:
    """{relpath: source} for the project's source files under `root`."""
    out: Dict[str, str] = {}
    root = os.path.abspath(root)
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in _SKIP_DIRS]
        for f in sorted(fns):
            if os.path.splitext(f)[1].lower() not in _SRC_EXT:
                continue
            p = os.path.join(dp, f)
            try:
                if os.path.getsize(p) > max_bytes:
                    continue
                with open(p, "r", encoding="utf-8", errors="replace") as fh:
                    out[os.path.relpath(p, root).replace("\\", "/")] = fh.read()
            except Exception:
                continue
            if len(out) >= max_files:
                return out
    return out


# --------------------------------------------------------------------------- #
# Signal + Finding model
# --------------------------------------------------------------------------- #
#: weight each signal KIND contributes to a fused score. Deterministic checker
#: and cross-file graph seams are strong; a lone syntactic smell is weak on its
#: own and only becomes interesting when something else agrees with it.
_WEIGHT = {
    "type": 5.0,     # dualgate authoritative type/compile error (independent)
    "seam": 5.0,     # repo_graph unresolved cross-file call    (independent)
    # A pattern_hi smell (assignment-in-condition `if (x=y)`, self-comparison,
    # unreachable code, empty control body) is NEAR-ALWAYS a real bug -- so on its
    # own it must clear MEDIUM (3.0) and reach the fixer. At the old 2.0 it scored
    # LOW and was dropped whenever nothing corroborated it, which on C/C++ is
    # ALWAYS (type is dropped on a broken toolchain, seam is skipped). That is how
    # an injected `if (keys = NULL)` was silently detected and then discarded.
    "pattern_hi": 3.0,   # near-always-real smell -> MEDIUM alone   (independent)
    "pattern_lo": 1.0,   # stylistic smell, only matters corroborated
}
#: reachability is a MULTIPLIER-style bonus, applied only when a real signal is
#: already present (never boosts pure noise into view).
_REACH_BONUS = 1.5
#: bonus for >=2 DISTINCT signal kinds coinciding at one site -- the whole point
#: of the mix: independent detectors agreeing is worth more than their sum.
_AGREE_BONUS = 2.0

_HI = 6.0
_MED = 3.0


@dataclass
class Signal:
    kind: str          # type | seam | wire | pattern_hi | pattern_lo
    file: str
    line: int
    message: str
    detail: str = ""
    symbol: str = ""   # the offending name (seam), for targeted enrichment


@dataclass
class Finding:
    file: str
    line: int
    title: str
    signals: List[Signal] = field(default_factory=list)
    score: float = 0.0
    reachable: bool = False
    enrichment: str = ""       # COMBINE output: definition site, real API, refs
    verdict: str = ""          # optional LLM judge verdict
    confirmed: Optional[bool] = None

    @property
    def confidence(self) -> str:
        if self.score >= _HI:
            return "HIGH"
        if self.score >= _MED:
            return "MEDIUM"
        return "LOW"

    @property
    def kinds(self) -> List[str]:
        return sorted({s.kind for s in self.signals})

    def loc(self) -> str:
        return f"{self.file}:{self.line}" if self.line else self.file


# --------------------------------------------------------------------------- #
# LOCATE -- run every independent detector, collect raw Signals
# --------------------------------------------------------------------------- #
#: compiler/toolchain messages that mean "the build isn't set up", not "the code
#: is buggy" -- a missing header, a file that can't be found/opened, a linker gap.
_ENV_NOISE = re.compile(
    r"no such file or directory|fatal error|cannot open|cannot find|"
    r"file not found|could not (open|find)|is not a directory|permission denied|"
    r"unable to (open|find)|ld returned|undefined reference|"
    r"command not found|not recognized as", re.I)
#: pure encoding/BOM parse complaints -- not a logic bug worth the fixer.
_ENCODING_NOISE = re.compile(
    r"non-printable character|byte order mark|\bBOM\b|U\+FEFF|"
    r"invalid character in identifier|codec can'?t (de|en)code|"
    r"source code string cannot contain null", re.I)


# Per-project memo of the type signal's verdict. Compiling a real project's
# toolchain is the single slowest thing in an audit, and audit_and_fix runs the
# audit TWICE (LOCATE, then a post-fix re-audit) -- so a codebase whose toolchain
# is broken or absent (a C-extension with no compile DB, a project that just
# won't build) would pay the full multi-second compile on EVERY pass only to
# discard every finding as cascade noise. Once a pass has learned the signal is
# unusable here, later passes short-circuit instead of recompiling. Given a TTL
# so a genuinely fixed toolchain is re-probed rather than written off forever.
_TYPE_VERDICT: Dict[str, Tuple[float, bool]] = {}   # root -> (expires_at, unusable)
_TYPE_VERDICT_TTL = 300.0


def _sig_type(files: List[str], root: str, timeout: float = 20.0) -> List[Signal]:
    """Deterministic toolchain errors via the dual gate (authoritative when a
    real type checker/compiler is present; silently empty when it is not).

    A real checker over a big repo is O(project) and slow, so it is WALL-CLOCK
    BOUNDED: if it overruns we move on with the graph/pattern signals rather than
    stalling the whole audit. Fusion is designed to work without this signal."""
    import concurrent.futures as _cf
    import time as _time

    key = os.path.abspath(root)
    v = _TYPE_VERDICT.get(key)
    if v and v[0] > _time.time() and v[1]:
        logger.info("type signal: skipped — toolchain already found unusable for "
                    "this project (avoids recompiling on the post-fix re-audit).")
        return []

    def _mark(unusable: bool) -> None:
        _TYPE_VERDICT[key] = (_time.time() + _TYPE_VERDICT_TTL, unusable)

    def _run():
        from thinking import dualgate
        return dualgate.static_check(files, root)

    try:
        with _cf.ThreadPoolExecutor(max_workers=1) as ex:
            res = ex.submit(_run).result(timeout=timeout)
    except _cf.TimeoutError:
        logger.warning(f"type signal timed out after {timeout}s "
                       f"({len(files)} files) -- using graph/pattern signals")
        _mark(True)     # a checker this slow is not going to help; skip it next pass
        return []
    except Exception as e:
        logger.debug(f"type signal skipped: {e}")
        _mark(True)
        return []

    # Drop BUILD-ENVIRONMENT noise. A missing header / file means the compiler
    # could not even preprocess -- that is a toolchain problem (no Python dev
    # headers, include paths not set), NOT a code bug. Every error from such a
    # file is downstream noise (`'PyObject' does not name a type` cascades from a
    # missing Python.h), so we DROP the whole file's type errors. Otherwise a
    # project that just isn't set up to build floods the audit with 20+ false
    # findings and hammers the model budget judging them.
    errs = res.errors or []
    poisoned = {e.get("file", "") for e in errs
                if _ENV_NOISE.search(e.get("message", "") or "")}
    files_with_errs = {e.get("file", "") for e in errs}
    # If headers/toolchain are missing across the project, the compiler can't
    # preprocess and EVERY type error is a cascade (`'PyObject' does not name a
    # type` <- missing Python.h). Distrust the whole type signal for this run --
    # a C-extension that isn't set up to build must not flood the audit with 20+
    # phantom findings and burn the model budget judging them.
    if len(poisoned) >= 3 or (files_with_errs and
                              len(poisoned) / len(files_with_errs) >= 0.3):
        logger.info(f"type signal: toolchain not set up for this project "
                    f"(missing headers in {len(poisoned)}/{len(files_with_errs)} "
                    f"file(s)); dropping all type findings as unreliable cascades.")
        _mark(True)     # don't recompile a project that can't preprocess
        return []
    _mark(False)        # the checker ran and produced usable output -- keep probing
    out, dropped = [], 0
    for e in errs:
        f = e.get("file", "")
        msg = e.get("message", "") or ""
        if f in poisoned or _ENV_NOISE.search(msg) or _ENCODING_NOISE.search(msg):
            dropped += 1
            continue
        out.append(Signal("type", f, int(e.get("line") or 0),
                          msg[:200], "toolchain type/compile"))
    if dropped:
        logger.info(f"type signal: dropped {dropped} build-environment error(s) "
                    f"(missing headers / toolchain not set up — not code bugs).")
    return out


def _sig_seam(rg) -> List[Signal]:
    """Cross-file wire breaks from the repo graph: a call whose target module
    lacks the name, a from-import that doesn't exist, a call defined nowhere."""
    try:
        from aeve_flow.repo_graph import resolve_calls
        rr = resolve_calls(rg)
    except Exception as e:
        logger.debug(f"seam signal skipped: {e}")
        return []
    reason = {
        "from-import-mismatch": "imported name not defined in the target module",
        "module-attr-mismatch": "module has no such attribute",
        "undefined-call": "call to a name defined nowhere in the repo",
    }
    # The seam detector is IMPORT-GRAPH shaped: it assumes a language where a
    # cross-file call resolves through a module/import system (Python, JS/TS, …).
    # For header+link languages (C/C++/etc.) that model does not hold — every
    # libc/API call (`memcpy`, `malloc`, `PyObject_*`) resolves to "no repo
    # definition" and floods as false `undefined-call`s. Skip those languages
    # here; their cross-file reasoning is done by the evidence-tree analyzer.
    _NO_SEAM = {".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".m", ".mm",
                ".ino", ".inl", ".ipp"}
    out = []
    for ref in rr.unresolved:
        if os.path.splitext(ref.file)[1].lower() in _NO_SEAM:
            continue
        callee = (ref.snippet or "").strip()[:80]
        m = re.search(r"([A-Za-z_][\w]*)\s*\(", ref.snippet or "")
        sym = m.group(1) if m else ""
        out.append(Signal("seam", ref.file, ref.line,
                          f"{reason.get(ref.kind, ref.kind)}: {callee}", ref.kind,
                          symbol=sym))
    return out


def _sig_wire(files: List[str], root: str) -> List[Signal]:
    """Relative-import breaks via blast -- a `from ..x import y` that reaches
    ABOVE the top-level package (a real ImportError at load time).

    NOTE: blast.wire_breaks() is deliberately NOT used here: it is literally
    resolve_calls() again, i.e. the SAME computation as the `seam` signal. Fusing
    a signal with a copy of itself would fake independent agreement. This `wire`
    detector is a genuinely DIFFERENT check (import-path validity), so when it
    agrees with `seam` the agreement means something."""
    try:
        from thinking import blast
        breaks = blast.relative_import_breaks(files, root)
    except Exception as e:
        logger.debug(f"wire signal skipped: {e}")
        return []
    out = []
    for b in breaks or []:
        out.append(Signal("wire", b.get("file", ""), int(b.get("line") or 0),
                          b.get("message", b.get("reason", "import break"))[:200],
                          "relative-import"))
    return out


# ---- AST pattern smells (Python) ------------------------------------------ #
class _SmellVisitor(ast.NodeVisitor):
    """Collect (line, level, message) bug smells. `level` is 'pattern_hi' for
    smells that are almost always real, 'pattern_lo' for stylistic ones that
    only matter when another signal agrees."""

    def __init__(self):
        self.hits: List[Tuple[int, str, str]] = []

    def _hi(self, node, msg):
        self.hits.append((getattr(node, "lineno", 0), "pattern_hi", msg))

    def _lo(self, node, msg):
        self.hits.append((getattr(node, "lineno", 0), "pattern_lo", msg))

    def visit_FunctionDef(self, node: ast.FunctionDef):
        for d in node.args.defaults + node.args.kw_defaults:
            if isinstance(d, (ast.List, ast.Dict, ast.Set)):
                self._hi(d, f"mutable default argument in {node.name}() -- "
                             "shared across calls")
        # bare method with a class body but no self/cls first param
        self.generic_visit(node)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ExceptHandler(self, node: ast.ExceptHandler):
        if node.type is None:
            self._lo(node, "bare `except:` swallows everything incl. "
                           "KeyboardInterrupt/SystemExit")
        # except-pass: silent swallow
        if (len(node.body) == 1 and isinstance(node.body[0], ast.Pass)):
            self._lo(node, "exception silently swallowed (except: pass)")
        self.generic_visit(node)

    def visit_Compare(self, node: ast.Compare):
        for op, comp in zip(node.ops, node.comparators):
            # `is`/`is not` against a literal -> real bug (identity of a literal)
            if isinstance(op, (ast.Is, ast.IsNot)) and isinstance(
                    comp, (ast.Constant,)) and not isinstance(
                    getattr(comp, "value", None), (bool, type(None))):
                self._hi(node, "`is`/`is not` compared to a literal -- use == "
                               "(identity is not equality)")
            # == None / != None
            if isinstance(op, (ast.Eq, ast.NotEq)) and isinstance(
                    comp, ast.Constant) and comp.value is None:
                self._lo(node, "compare to None with ==/!= -- use is/is not")
        # self-comparison  a == a  (typo for a different operand)
        try:
            if (len(node.ops) == 1 and isinstance(node.ops[0], (ast.Eq, ast.NotEq,
                    ast.Lt, ast.Gt, ast.LtE, ast.GtE))
                    and ast.dump(node.left) == ast.dump(node.comparators[0])):
                self._hi(node, "self-comparison (a OP a) is constant -- likely a "
                               "typo for a different operand")
        except Exception:
            pass
        self.generic_visit(node)

    def visit_Assert(self, node: ast.Assert):
        if isinstance(node.test, ast.Tuple) and node.test.elts:
            self._hi(node, "assert on a non-empty tuple is ALWAYS true -- the "
                           "assertion never fires")
        self.generic_visit(node)

    def visit_Try(self, node: ast.Try):
        for b in node.finalbody:
            if isinstance(b, (ast.Return, ast.Break, ast.Continue)):
                self._hi(b, "return/break/continue inside `finally` swallows "
                            "exceptions from the try body")
        self.generic_visit(node)


def _unreachable(tree: ast.AST) -> List[Tuple[int, str, str]]:
    """Statements after an unconditional return/raise/break/continue in the same
    block -- dead code, often a real logic error."""
    out: List[Tuple[int, str, str]] = []
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if not isinstance(body, list):
            continue
        for i, st in enumerate(body[:-1]):
            if isinstance(st, (ast.Return, ast.Raise, ast.Break, ast.Continue)):
                nxt = body[i + 1]
                # a trailing string/`...`/comment-only isn't real dead code
                if isinstance(nxt, ast.Expr) and isinstance(
                        getattr(nxt, "value", None), ast.Constant):
                    continue
                out.append((getattr(nxt, "lineno", 0), "pattern_hi",
                            "unreachable code after "
                            f"{type(st).__name__.lower()}"))
                break
    return out


def _dup_dict_keys(tree: ast.AST) -> List[Tuple[int, str, str]]:
    out: List[Tuple[int, str, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            seen = set()
            for k in node.keys:
                if isinstance(k, ast.Constant) and isinstance(
                        k.value, (str, int, float, bool)):
                    if k.value in seen:
                        out.append((getattr(node, "lineno", 0), "pattern_hi",
                                    f"duplicate dict key {k.value!r} -- earlier "
                                    "value is lost"))
                    seen.add(k.value)
    return out


def _sig_pattern(files: Dict[str, str]) -> List[Signal]:
    """AST bug smells. Python goes through the stdlib `ast` (rich, Python-specific
    smells: mutable defaults, duplicate dict keys, assert-on-tuple, …). EVERY
    OTHER language goes through tree-sitter (thinking.smells_ts) so the
    deterministic pattern tier covers C/C++/Go/Rust/Java/JS/TS/… -- the classic
    `if (x = y)`, `a == a`, `if (c);`, dead-code-after-return bugs -- instead of
    being blind on 80+ languages. Same (line, level, message) shape either way."""
    out: List[Signal] = []
    for rel, src in files.items():
        if rel.endswith(".py"):
            try:
                tree = ast.parse(src)
            except Exception:
                continue
            v = _SmellVisitor()
            v.visit(tree)
            hits = list(v.hits) + _unreachable(tree) + _dup_dict_keys(tree)
            tag = "ast pattern"
        else:
            try:
                from thinking.smells_ts import ts_smells
                hits = ts_smells(rel, src)
            except Exception as e:
                logger.debug(f"ts pattern skipped for {rel}: {e}")
                hits = []
            tag = "tree-sitter pattern"
        for line, level, msg in hits:
            out.append(Signal(level, rel, int(line or 0), msg, tag))
    return out


# --------------------------------------------------------------------------- #
# reachability -- which modules are on an import path from an entry point
# --------------------------------------------------------------------------- #
def _reachable_files(rg, files: Dict[str, str]) -> set:
    """Modules reachable (transitively) from an entry file via imports. A break
    in a reachable module is far more likely to bite at runtime."""
    try:
        edges: Dict[str, set] = {}
        repo_relpaths = set(files.keys())
        for rel in files:
            # imports_from / module_heads now hold RESOLVED repo relpaths, so an
            # edge is just their values (a from-import's home module, or a bound
            # repo module) restricted to files that exist in this repo.
            frm = getattr(rg, "imports_from", {}).get(rel, {}) or {}
            heads = getattr(rg, "module_heads", {}).get(rel, {}) or {}
            tgts = {p for p in list(frm.values()) + list(heads.values())
                    if p in repo_relpaths}
            edges[rel] = tgts
        entries = [r for r in files if os.path.basename(r).lower() in _ENTRY]
        if not entries:                     # no obvious entry -> treat all as live
            return set(files.keys())
        seen, stack = set(), list(entries)
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(edges.get(cur, ()))
        return seen or set(files.keys())
    except Exception:
        return set(files.keys())


# --------------------------------------------------------------------------- #
# FUSE -- group signals by site, score by agreement
# --------------------------------------------------------------------------- #
def _cluster(signals: List[Signal], window: int = 4) -> List[List[Signal]]:
    """Group signals in the same file that sit within `window` lines of each
    other -- they describe the same defect. Agglomerative (not fixed buckets) so
    a type error at line 40 and a seam at 42 fuse, without splitting on an
    arbitrary bucket boundary. File-level signals (line 0) cluster on their own."""
    by_file: Dict[str, List[Signal]] = {}
    for s in signals:
        by_file.setdefault(s.file, []).append(s)
    clusters: List[List[Signal]] = []
    for _file, sigs in by_file.items():
        sigs.sort(key=lambda s: s.line)
        cur: List[Signal] = []
        last = None
        for s in sigs:
            if cur and (s.line == 0 or last == 0 or s.line - last > window):
                clusters.append(cur)
                cur = []
            cur.append(s)
            last = s.line
        if cur:
            clusters.append(cur)
    return clusters


def _fuse(signals: List[Signal], reachable: set) -> List[Finding]:
    findings: List[Finding] = []
    for sigs in _cluster(signals):
        file = sigs[0].file
        line = min((s.line for s in sigs if s.line), default=0)
        kinds = {s.kind for s in sigs}
        score = sum(_WEIGHT.get(k, 0.0) for k in kinds)      # distinct kinds
        if len(kinds) >= 2:
            score += _AGREE_BONUS
        is_reach = file in reachable
        # reachability amplifies ONLY a site that already carries a strong,
        # independent signal (a type error or a cross-file seam) -- never a lone
        # syntactic smell. A real break on a live import path is what we want to
        # push into HIGH; a mutable-default in a reachable file is still just a
        # smell.
        if is_reach and ({"type", "seam"} & kinds):
            score += _REACH_BONUS
        # a lone low pattern in an unreachable/again file stays low by design
        title = max(sigs, key=lambda s: _WEIGHT.get(s.kind, 0)).message
        findings.append(Finding(file=file, line=line, title=title,
                                 signals=sigs, score=round(score, 1),
                                 reachable=is_reach))
    findings.sort(key=lambda f: (-f.score, f.file, f.line))
    return findings


# --------------------------------------------------------------------------- #
# ENRICH (COMBINE) -- chain the primitives to describe each finding precisely
# --------------------------------------------------------------------------- #
def _read_block(files: Dict[str, str], file: str, line: int,
                radius: int = 6) -> str:
    src = files.get(file, "")
    if not src:
        return ""
    lines = src.splitlines()
    lo = max(0, (line or 1) - 1 - radius)
    hi = min(len(lines), (line or 1) + radius)
    return "\n".join(f"{i+1:>5} | {lines[i]}" for i in range(lo, hi))


def _close_names(target: str, candidates, n: int = 5) -> List[str]:
    import difflib
    return difflib.get_close_matches(target, list(candidates), n=n, cutoff=0.5)


def _enrich(rg, files: Dict[str, str], f: Finding) -> str:
    """COMBINE: chain the reference/def primitives so the judge/fixer sees the
    real definition and API, not a bare line. For a SEAM finding this is the
    smoking gun: the dangling name, the module it was expected in, that module's
    ACTUAL exports, and the closest real names (a fixer's candidate set)."""
    from aeve_flow.repo_graph import defined_in, class_info, find_references
    parts: List[str] = []
    blk = _read_block(files, f.file, f.line)
    if blk:
        parts.append("CODE:\n" + blk)

    # Enrich the ACTUAL offending symbols from the seam signals (not arbitrary
    # attribute accesses on the line).
    seam_syms = [s.symbol for s in f.signals if s.kind == "seam" and s.symbol]
    binds = getattr(rg, "file_binds", {})
    frm = getattr(rg, "imports_from", {}).get(f.file, {})
    heads = getattr(rg, "module_heads", {}).get(f.file, {})
    for nm in dict.fromkeys(seam_syms):
        defs = defined_in(rg, nm)
        if defs:
            where = ", ".join(f"{d['file']}:{d['line']}" for d in defs[:3])
            parts.append(f"`{nm}` IS defined at {where} — but not reachable from "
                         "the call site's imports (wrong module / not exported).")
            ci = class_info(rg, nm)
            if ci and ci[0].get("methods"):
                parts.append(f"  class `{nm}` methods: "
                             + ", ".join(ci[0]["methods"][:12]))
            continue
        # dangling: name the module it was expected in and what that module
        # ACTUALLY offers, plus the closest real names.
        tgt = frm.get(nm) or heads.get(nm)
        defs_map = getattr(rg, "file_defs", {})
        if tgt and tgt in binds:
            # prefer real public functions/classes for the candidate set
            pub = sorted(n for n in defs_map.get(tgt, set())
                         if not n.startswith("_"))
            exports = pub or sorted(binds.get(tgt, set()))
            near = _close_names(nm, exports)
            parts.append(f"`{nm}` is NOT defined in `{tgt}` (the module it is "
                         f"imported from).")
            if near:
                parts.append(f"  closest real names there: {', '.join(near)}")
            parts.append(f"  `{tgt}` public API: " + ", ".join(exports[:14])
                         + (" …" if len(exports) > 14 else ""))
        else:
            all_defs = set()
            for s in binds.values():
                all_defs |= s
            near = _close_names(nm, all_defs)
            parts.append(f"`{nm}` is DEFINED NOWHERE in the repo (dangling call).")
            if near:
                parts.append(f"  did you mean: {', '.join(near)}")
        refs = find_references(rg, nm, max_sites=6)
        if len(refs) > 1:
            parts.append("  same name used at: "
                         + ", ".join(r.loc() for r in refs[:6]))
    return "\n".join(parts)


# --------------------------------------------------------------------------- #
# JUDGE (optional LLM) -- confirm/reject the top enriched candidates
# --------------------------------------------------------------------------- #
async def _judge(findings: List[Finding], task: str, model: str,
                 budget=None, top: int = 10, timeout: float = 45.0,
                 strict: bool = False) -> None:
    """Median-LLM pass: for the top enriched findings, ask a model whether the
    defect is real. Mutates `.verdict`/`.confirmed` in place. No-op if no model
    (pure deterministic fusion is the result then).

    `strict` = adversarial refutation for UNVERIFIED, single-agent findings (the
    map-reduce LOCATE output has no corroborating signal): default to NOT_REAL
    unless the actual code plainly contains the defect. This is what stops a
    hallucinated 'bug' from being 'fixed' into otherwise-correct code."""
    if not model:
        return
    try:
        from thinking.llm import acompletion
    except Exception:
        return
    sem = asyncio.Semaphore(3)

    async def one(f: Finding):
        async with sem:
            if strict:
                sysmsg = ("You are a STRICT, skeptical code reviewer. A previous "
                          "agent CLAIMED a defect; your job is to REFUTE it. Read "
                          "the actual code and decide whether the described bug is "
                          "REALLY present. Answer in this exact form:\n"
                          "VERDICT: REAL | NOT_REAL | UNSURE\n"
                          "WHY: <one line citing the code>\n"
                          "Default to NOT_REAL. Only say REAL if the code PLAINLY "
                          "contains the defect as described and editing it would "
                          "be a genuine fix. A plausible-sounding claim, a style "
                          "nitpick, or 'might be' is NOT_REAL — we must not edit "
                          "correct code.")
            else:
                sysmsg = ("You are a precise bug judge. Given a suspected defect "
                          "with its code and cross-file context, answer in this "
                          "exact form:\n"
                          "VERDICT: REAL | NOT_REAL | UNSURE\n"
                          "WHY: <one line>\n"
                          "Judge only what the evidence supports. A cross-file "
                          "mismatch or dangling reference with agreeing signals "
                          "is usually REAL.")
            usr = (f"TASK CONTEXT: {task}\n\n"
                   f"SUSPECTED DEFECT at {f.loc()} "
                   f"(fused confidence {f.confidence}, signals: "
                   f"{', '.join(f.kinds)}):\n{f.title}\n\n"
                   f"EVIDENCE:\n{f.enrichment[:2500]}")
            try:
                r = await asyncio.wait_for(acompletion(
                    model, [{"role": "system", "content": sysmsg},
                            {"role": "user", "content": usr}],
                    temperature=0.0, max_tokens=120, budget=budget,
                    phase="research"), timeout=timeout)
                txt = (r.choices[0].message.content or "").strip()
                f.verdict = txt
                m = re.search(r"VERDICT:\s*(REAL|NOT_REAL|UNSURE)", txt, re.I)
                if m:
                    v = m.group(1).upper()
                    f.confirmed = True if v == "REAL" else (
                        False if v == "NOT_REAL" else None)
            except Exception as e:
                logger.debug(f"judge failed on {f.loc()}: {e}")

    await asyncio.gather(*[one(f) for f in findings[:top]])


# --------------------------------------------------------------------------- #
# The fused `find_bugs` tool  (MIX)  +  the audit orchestration (COMBINE)
# --------------------------------------------------------------------------- #
def find_bugs(root: str, files: Optional[Dict[str, str]] = None,
              *, run_type: Optional[bool] = None,
              type_timeout: float = 20.0, enrich_top: int = 25) -> List[Finding]:
    """MIX: the single fused tool. Runs every independent detector, fuses their
    votes by site into confidence-scored Findings, enriches each. Deterministic;
    no model needed. Returns findings ranked by fused confidence (highest first).

    `run_type` toggles the (slow, toolchain) type signal: None = auto (on unless
    AEVE_AUDIT_TYPE=0). The graph/pattern/reach signals always run and are fast.
    """
    root = os.path.abspath(root)
    files = files if files is not None else collect_source(root)
    if not files:
        return []
    abs_paths = [os.path.join(root, r) for r in files]

    # build the repo graph once, reuse across seam/enrich/reach
    try:
        from aeve_flow.repo_graph import build_repo
        rg = build_repo(files)
    except Exception as e:
        logger.debug(f"repo graph failed: {e}")
        rg = None

    if run_type is None:
        run_type = os.environ.get("AEVE_AUDIT_TYPE", "1") != "0"

    # Independent detectors only -- see _sig_wire's note on why blast.wire_breaks
    # (a duplicate of seam) is intentionally excluded from the fusion.
    signals: List[Signal] = []
    if run_type:
        signals += _sig_type(abs_paths, root, timeout=type_timeout)
    if rg is not None:
        signals += _sig_seam(rg)
    signals += _sig_pattern(files)

    reachable = _reachable_files(rg, files) if rg is not None else set(files)
    findings = _fuse(signals, reachable)

    # COMBINE: enrich by chaining the reference/def primitives. Enrichment walks
    # the graph per site, so only the TOP findings (the ones we rank/show/judge)
    # are enriched -- the long low-confidence tail costs nothing.
    if rg is not None:
        for f in findings[:enrich_top]:
            try:
                f.enrichment = _enrich(rg, files, f)
            except Exception as e:
                logger.debug(f"enrich failed {f.loc()}: {e}")
    return findings


async def audit(root: str, task: str = "audit the project for bugs",
                model: str = "", budget=None, *, top: int = 12,
                min_confidence: str = "LOW",
                run_type: Optional[bool] = None) -> Tuple[List[Finding], str]:
    """Full LOCATE -> ENRICH -> JUDGE pipeline. Returns (findings, report).

    Runs the deterministic fusion always; if `model` is given, adds the LLM
    judge over the top enriched candidates. `min_confidence` filters the report.
    `run_type` toggles the slow toolchain signal (None = auto/env default).
    """
    findings = find_bugs(root, run_type=run_type)
    order = {"HIGH": 3, "MEDIUM": 2, "LOW": 1}
    floor = order.get(min_confidence.upper(), 1)
    shown = [f for f in findings if order[f.confidence] >= floor]

    if model and shown:
        await _judge(shown, task, model, budget=budget, top=top)

    return findings, render_report(shown, total=len(findings))


def render_report(findings: List[Finding], total: Optional[int] = None) -> str:
    if not findings:
        return "No bugs surfaced by the fused signals."
    out: List[str] = []
    n_hi = sum(1 for f in findings if f.confidence == "HIGH")
    head = f"# Audit — {len(findings)} finding(s)"
    if total is not None and total != len(findings):
        head += f" (of {total} total; low-confidence noise filtered)"
    out.append(head)
    out.append(f"_{n_hi} HIGH-confidence; ranked by fused signal agreement._\n")
    for i, f in enumerate(findings, 1):
        tag = f.confidence
        if f.confirmed is True:
            tag += " ✓ judge:REAL"
        elif f.confirmed is False:
            tag += " ✗ judge:NOT_REAL"
        out.append(f"## {i}. [{tag}]  {f.loc()}")
        out.append(f"{f.title}")
        out.append(f"_score {f.score} · signals: {', '.join(f.kinds)}"
                   + (" · reachable" if f.reachable else "") + "_")
        if len(f.signals) > 1:
            for s in f.signals:
                out.append(f"  - ({s.kind}) {s.message}")
        if f.enrichment:
            out.append("\n<details><summary>context</summary>\n\n```\n"
                       + f.enrichment[:1600] + "\n```\n</details>")
        if f.verdict:
            out.append(f"> judge: {f.verdict.splitlines()[0][:200]}")
        out.append("")
    return "\n".join(out)


# FIX (hand-off to the tiered region fixer) ---------------------------------- #
def to_fix_errors(findings: List[Finding]) -> List[Dict]:
    """Convert findings into the fixer's `{file, line, message}` format. The
    message carries the ENRICHMENT (the target module's real API, the closest
    real names, every signal at the site) so the region fixer edits the seam
    precisely instead of guessing from a bare line."""
    out: List[Dict] = []
    for f in findings:
        parts = [f.title,
                 "ISSUES AT THIS SITE:"] + [f"  - {s.message}" for s in f.signals]
        if f.enrichment:
            parts += ["", "CONTEXT (real definitions / available API):",
                      f.enrichment]
        out.append({"file": f.file, "line": f.line, "message": "\n".join(parts)})
    return out


async def fix_findings(root: str, findings: List[Finding], fixer_model: str,
                       budget=None) -> int:
    """FIX: hand the enriched findings to the tiered region fixer. Returns the
    number of files rewritten. No-op without a fixer model (detection-only)."""
    if not fixer_model or not findings:
        return 0
    try:
        from thinking.fixer import repair_errors
    except Exception as e:
        logger.debug(f"fixer unavailable: {e}")
        return 0
    return await repair_errors(root, to_fix_errors(findings), fixer_model,
                               budget=budget)


async def map_reduce_locate(root: str, task: str, model: str, budget=None, *,
                            top: int = 10, concurrency: int = 3,
                            timeout: float = 120.0) -> List[Finding]:
    """MAP-REDUCE LOCATE for a described bug the deterministic signals can't
    catch (subtle in-language logic). Instead of ONE ReAct agent exploring turn
    by turn, fan out ONE single-shot diagnostic agent PER candidate file (ranked
    by relevance), each asked 'is the described bug in THIS file, and where?'.
    Parallel, bounded, no ReAct loop. The located sites become Findings the
    region fixer can act on -- so the whole fix path stays multi-agent."""
    from thinking.llm import acompletion
    if not model:
        return []
    files = collect_source(root)
    if not files:
        return []
    # rank by relevance: reuse the reviewer's ranking (entry points + size), then
    # boost any file the task names explicitly.
    try:
        from thinking.reviewer import _rank_files
        ranked = _rank_files(files)
    except Exception:
        ranked = list(files.keys())
    tl = (task or "").lower()
    ranked.sort(key=lambda r: (os.path.basename(r).lower() not in tl
                               and r.lower() not in tl))
    picks = ranked[:top]
    sem = asyncio.Semaphore(max(1, concurrency))
    _ui("log_thought", f"Map-reduce locate: {len(picks)} diagnostic agents in "
        f"parallel (no research loop)…")

    async def _one(rel: str) -> List[Finding]:
        async with sem:
            src = files.get(rel, "")
            numbered = "\n".join(f"{i+1:>5}| {ln}"
                                 for i, ln in enumerate(src.splitlines()[:900]))
            sysmsg = ("You are a precise bug LOCATOR. Given a BUG REPORT and ONE "
                      "source file (line-numbered), find EVERY defect in THIS "
                      "file — not just one. Report each on its own line:\n"
                      "`LINE: <n> | <the concrete defect and the fix in one line>`\n"
                      "Include ALL bugs you can find that relate to the report "
                      "(logic errors, off-by-one, wrong operator/flag, leaks, "
                      "missing free/return, bad format string, encoding). Cite "
                      "REAL line numbers shown. If this file has none, reply "
                      "with exactly `NONE`. No prose, no fences.")
            usr = f"BUG REPORT:\n{task}\n\nFILE `{rel}`:\n{numbered}"
            try:
                r = await asyncio.wait_for(acompletion(
                    model, [{"role": "system", "content": sysmsg},
                            {"role": "user", "content": usr}],
                    temperature=0.0, max_tokens=700, budget=budget,
                    phase="research"), timeout=timeout)
                txt = (r.choices[0].message.content or "").strip()
            except Exception as e:
                logger.debug(f"locate agent failed on {rel}: {e}")
                return []
            _ui("log_tool_result", "locate", f"scanned {rel}")
            if not txt or txt.strip().upper().startswith("NONE"):
                return []
            out: List[Finding] = []
            for m in re.finditer(r"LINE:\s*(\d+)\s*\|\s*(.+)", txt):
                line = int(m.group(1))
                why = m.group(2).strip()[:200]
                out.append(Finding(
                    file=rel, line=line, title=why,
                    signals=[Signal("llm-locate", rel, line, why, "diagnostic")],
                    score=4.0))          # MEDIUM: an LLM-located, fixable site
            return out

    groups = await asyncio.gather(*[_one(r) for r in picks])
    located = [f for g in groups for f in g]
    # enrich each located site with the real block/API for the fixer
    try:
        from aeve_flow.repo_graph import build_repo
        rg = build_repo(files)
        for f in located:
            try:
                f.enrichment = _enrich(rg, files, f)
            except Exception:
                pass
    except Exception:
        pass
    return located


async def audit_and_fix(root: str, task: str, model: str = "",
                        fixer_model: str = "", budget=None, *,
                        top: int = 12, min_confidence: str = "MEDIUM",
                        run_type: Optional[bool] = None,
                        fast_model: str = ""
                        ) -> Tuple[List[Finding], str]:
    """PRIMARY: canonical-diff vs the git baseline (deterministic, line-precise,
    no false positives on unchanged idioms). Only when there is NO baseline does it
    fall back to the cold lane (deterministic smells + the nested analyzer)."""
    order = {"HIGH": 3, "MEDIUM": 2, "LOW": 1}
    want_fix = _CHANGE_RE.search((task or "").lower()) is not None
    _fx = (fixer_model or "").strip() or (model or "").strip()

    # ---- LANE 1: CANONICAL DIFF vs git baseline -------------------------------
    # A regression IS the diff from the known-good version. If the project is a
    # git repo with changes, this is the whole answer -- exact changed statements,
    # nothing invented, idioms that were always there structurally excluded.
    try:
        from thinking import canonical_diff as _cd
        if _cd.has_baseline(root):
            _diff = _cd.find_bugs_by_diff(root)
            if _diff:
                logger.info(f"canonical-diff (primary): {len(_diff)} diverged "
                            f"site(s) vs baseline; skipping the LLM lane.")
                report = ("_Bugs found by CANONICAL DIFF against the git baseline "
                          "— the exact statements that changed from the known-good "
                          "version (deterministic, no model guessing)._\n\n"
                          + render_report(_diff, total=len(_diff)))
                if want_fix and _fx:
                    n = await fix_findings(root, _diff, _fx, budget=budget)
                    report = (f"_Canonical-diff + region-fix: reverted/fixed {n} "
                              f"diverged site(s)._\n\n" + report)
                return _diff, report
    except Exception as e:
        logger.warning(f"canonical-diff lane skipped ({e}); using the cold lane.")

    # ---- LANE 2 (cold: no baseline): deterministic smells + nested analyzer ---
    findings, report = await audit(root, task, model=model, budget=budget,
                                   top=top, min_confidence=min_confidence,
                                   run_type=run_type)
    # Aeve convention: an empty fixer_model means "use the thinking model" for the
    # region fixer, not "don't fix". Resolve it so a "diagnose AND fix" request
    # actually applies edits even when no dedicated small fixer model is set.
    _fx = (fixer_model or "").strip() or (model or "").strip()
    if want_fix and _fx:
        fixable = [f for f in findings
                   if order[f.confidence] >= 3 and f.confirmed is not False]
        # FALLBACK (still multi-agent, no ReAct): if the deterministic signals
        # located nothing to fix, fan out map-reduce LOCATE agents to find the
        # described bug, then fix those sites with the same region fixer.
        _located = []
        if not fixable and model:
            # LOCATE via the nested-agent tree over the deterministic evidence
            # tree (collect -> ranked/pruned tree -> triage -> parallel deep ->
            # synthesize). This replaced the per-file "spray" that produced 59
            # junk candidates: the tree is token-cheap, triage bounds the fan-out,
            # and synthesis dedupes -- so far fewer, sharper candidates reach the
            # strict verifier below.
            try:
                from thinking.analyzer import nested_analyze
                _located = await nested_analyze(root, task, model, budget=budget,
                                                fast_model=fast_model)
            except Exception as e:
                logger.warning(f"nested analyze failed ({e}); "
                               f"falling back to per-file locate.")
                _located = await map_reduce_locate(root, task, model, budget=budget)
            # dedupe + cap.
            _seen, _uniq = set(), []
            for f in _located:
                k = (f.file, f.line)
                if k not in _seen:
                    _seen.add(k); _uniq.append(f)
            # The nested tree's SYNTHESIS level is the (adversarial) verification
            # gate -- one call, not a second per-finding judge fan-out that a low
            # RPM would throttle to death (and whose failures silently dropped
            # everything -> "0 survived"). Keep MEDIUM+ from that strict synthesis;
            # drop LOW as unconfident.
            _kept = [f for f in _uniq if f.score >= 4.0][:12]
            logger.info(f"nested analyze: {len(_uniq)} candidate(s), "
                        f"{len(_kept)} kept after strict synthesis (med+).")
            _located = _kept
            fixable = _located
        n = await fix_findings(root, fixable, _fx, budget=budget)
        if n:
            # The post-fix re-audit only summarises what remains; it does NOT need
            # the slow toolchain compile again (it already ran in the LOCATE pass,
            # and on a broken/absent toolchain it just burns seconds to discard
            # everything). Force the type signal off here -- the graph/pattern/reach
            # signals still run and are fast.
            findings, report = await audit(root, task, model=model,
                                           budget=budget, top=top,
                                           min_confidence=min_confidence,
                                           run_type=False)
            findings = findings or []
            if _located:
                # surface the acted-on sites so the caller sees work WAS done
                # (the deterministic re-audit alone may be empty), and it does
                # not needlessly fall through to a ReAct pass.
                findings = _located + findings
                report = (f"_Nested-analysis locate + region fix applied to {n} "
                          f"file(s) (evidence tree → triage → parallel deep → "
                          f"synthesize → verify; no research loop). Re-audit "
                          f"below._\n\n" + report)
            report = (f"_Applied fixes to {n} file(s); re-audit below._\n\n"
                      + report)
        elif _located:
            # The nested loop FOUND real bugs but the region fixer could not
            # auto-apply the edits (typically the SEARCH block didn't match the
            # source byte-for-byte). This MUST stay on the multi-agent path: the
            # located sites ARE the answer. Surfacing them keeps the caller from
            # falling through to a ReAct edit loop (which is what "asked for a plan
            # then ran ReAct" was) -- the whole point of the nested loop is that it,
            # not a hand-rolled read/edit loop, owns a fix-existing task.
            findings = _located + (findings or [])
            report = ("_Nested analysis located the bug(s) below (evidence tree → "
                      "triage → parallel deep → synthesize). The region fixer could "
                      "not auto-apply every edit — the SEARCH text did not match the "
                      "source exactly — so the sites are reported for a targeted "
                      "follow-up rather than handed to a ReAct loop._\n\n"
                      + render_report(_located, total=len(_located)))
    return findings, report


import re as _re2
_CHANGE_RE = _re2.compile(
    r"\b(fix|fixe[sd]|repair|patch|correct|resolve|and fix)\b")


# request routing --------------------------------------------------------------
_AUDIT_KW = ("find bugs", "find any bugs", "audit", "hunt bugs", "bug hunt",
             "find and fix", "spot bugs", "detect bugs", "any bugs",
             "check for bugs", "look for bugs")


def is_audit_request(task: str) -> bool:
    t = (task or "").lower()
    return any(k in t for k in _AUDIT_KW)
