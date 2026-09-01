"""
code2english — render Python source as English logic, for embedding-based search.

WHAT THIS IS FOR
    Turn every function in a repo into one English sentence-block, embed those
    with a small/fast English model, and match a symptom described in English
    against them to get an approximate location. The English text is a SEARCH
    SURFACE, never something a model is asked to edit: fixes always happen on
    the raw source, which is why every unit carries file+line back to it.

THE TWO THINGS THAT MAKE OR BREAK IT

1.  Identifiers carry the domain signal, so they are NOT erased. They are
    split into words (`formatBalance` -> "format balance") and kept verbatim in
    a dictionary for exact O(1) retrieval both ways. Erasing them is what killed
    the vector rank once already: embedding `DEF@a = DEF@b * 8` and cosine-
    matching it against an English query is noise on both sides.

2.  Negation is rendered LOUDLY. This is the whole risk of the approach.
    "if the value is not set" vs "if the value is set" differ by one soft token
    in fifteen, and embedding models are famously weak on negation -- so an
    inverted `is None` check, the single most common planted-bug shape, would
    embed almost identically to the correct code. So polarity is emitted as a
    distinct loud token (`IS-NONE` / `IS-NOT-NONE`, `EQUALS` / `NOT-EQUALS`)
    rather than as an English word buried in a clause. It does not make the
    embedder understand correctness -- nothing here does -- but it stops the
    two polarities from collapsing onto the same point.

Operators are never softened into prose ("is equal to"): `==`, `is`, `===` and
`.equals()` are different bugs in different languages, and "are equal" erases
exactly the distinction a bug lives in.
"""
from __future__ import annotations

import argparse
import ast
import json
import logging
import math
import os
import re
import sys
from functools import lru_cache
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional, Tuple

# --------------------------------------------------------------------------- #
# Symbol dictionary
# --------------------------------------------------------------------------- #
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


_SPLIT_SEP = re.compile(r"[_\-.]+")
#: Every fallback path here logs rather than raising -- and used an
#: undefined name, so `c2e_render failed; using the Python renderer`
#: raised NameError INSTEAD of falling back. A recovery path that has
#: never been executed is not a recovery path.
_logger = logging.getLogger(__name__)

_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]+")


def _safe_text(s: str) -> str:
    """Drop anything that cannot survive a UTF-8 round trip (lone surrogates)."""
    return s.encode("utf-8", "replace").decode("utf-8", "replace")


@lru_cache(maxsize=1 << 18)
def split_identifier(name: str) -> str:
    """`formatBalance_v2` -> "format balance v2". Retrieval-friendly words.

    Memoised: identifiers repeat enormously both within a file and across a
    repo (`self`, `config`, `async_write_ha_state`), and this is called once per
    word occurrence on every file in the gate. The cache turns the repo-wide
    cost from "every occurrence" into "every distinct identifier".
    """
    parts = []
    for chunk in _SPLIT_SEP.split(name or ""):
        if not chunk:
            continue
        parts.extend(p for p in _CAMEL.split(chunk) if p)
    return " ".join(p.lower() for p in parts) or (name or "")


class SymbolDict:
    """Bidirectional identifier <-> token map.

    `words` mode keeps the split words (best for retrieval: the domain signal
    survives). `opaque` mode emits SYM_<n> (maximal normalisation: use it to
    measure how much of a match is structure vs vocabulary). Either way the
    exact original is recoverable in O(1), which is the point of the dict.
    """

    def __init__(self, mode: str = "words"):
        if mode not in ("words", "opaque"):
            raise ValueError("mode must be 'words' or 'opaque'")
        self.mode = mode
        self.to_token: Dict[str, str] = {}
        self.to_name: Dict[str, str] = {}

    def token(self, name: str) -> str:
        name = name or ""
        hit = self.to_token.get(name)
        if hit is not None:
            return hit
        if self.mode == "opaque":
            tok = f"SYM_{len(self.to_token)}"
        else:
            tok = split_identifier(name)
            # Two identifiers can split to the same words (`getUser`/`get_user`).
            # Keep the first mapping for reverse lookup and let both share the
            # token: for retrieval that collision is a feature, and the unit's
            # own `symbols` list still names the exact original.
            self.to_name.setdefault(tok, name)
        self.to_token[name] = tok
        self.to_name.setdefault(tok, name)
        return tok

    def name(self, token: str) -> Optional[str]:
        return self.to_name.get(token)

    def as_dict(self) -> Dict[str, str]:
        return dict(self.to_name)


# --------------------------------------------------------------------------- #
# Operator vocabulary -- loud, distinct, never softened into a clause
# --------------------------------------------------------------------------- #
_CMP = {
    ast.Eq: "EQUALS", ast.NotEq: "NOT-EQUALS",
    ast.Lt: "LESS-THAN", ast.LtE: "LESS-OR-EQUAL",
    ast.Gt: "GREATER-THAN", ast.GtE: "GREATER-OR-EQUAL",
    ast.In: "CONTAINED-IN", ast.NotIn: "NOT-CONTAINED-IN",
    ast.Is: "IS-IDENTICAL", ast.IsNot: "IS-NOT-IDENTICAL",
}
_BIN = {
    ast.Add: "plus", ast.Sub: "minus", ast.Mult: "times",
    ast.Div: "TRUE-DIVIDED-BY", ast.FloorDiv: "FLOOR-DIVIDED-BY",
    ast.Mod: "modulo", ast.Pow: "to the power of",
    ast.LShift: "shifted left by", ast.RShift: "shifted right by",
    ast.BitOr: "bitwise-or", ast.BitAnd: "bitwise-and", ast.BitXor: "bitwise-xor",
}
_BOOL = {ast.And: "AND", ast.Or: "OR"}
_UNARY = {ast.Not: "NOT", ast.USub: "negative", ast.UAdd: "positive",
          ast.Invert: "bitwise-not"}


@dataclass
class Unit:
    """One function, in both worlds: English for matching, file/line for fixing."""
    qname: str
    file: str
    line: int
    end_line: int
    english: str                      # the function itself, no repo context
    symbols: List[str] = field(default_factory=list)
    context: str = ""                 # "in <path>, class <X>" -- embedding only


class Renderer(ast.NodeVisitor):
    def __init__(self, sym: SymbolDict):
        self.s = sym
        self.seen: List[str] = []

    # ---- expressions ---- #
    def expr(self, n) -> str:
        if n is None:
            return "nothing"
        m = getattr(self, "_e_" + type(n).__name__, None)
        return m(n) if m else type(n).__name__.lower()

    def _e_Name(self, n):
        self.seen.append(n.id)
        return self.s.token(n.id)

    def _e_Attribute(self, n):
        self.seen.append(n.attr)
        return f"{self.expr(n.value)} dot {self.s.token(n.attr)}"

    def _e_Constant(self, n):
        v = n.value
        if v is None:
            return "NONE"
        if v is True:
            return "TRUE"
        if v is False:
            return "FALSE"
        if isinstance(v, str):
            # A Python source file may hold a lone surrogate in a literal
            # (`"\ud800"` is legal in source and `ast` hands back a str
            # containing the real surrogate). That string cannot be UTF-8
            # encoded, so it blew up later at the hashing step -- a mile from
            # the file that caused it. Scrub it at the point it enters.
            return f'the text "{_safe_text(v[:40])}"'
        return f"the value {v!r}"

    def _e_Call(self, n):
        args = ", ".join(self.expr(a) for a in n.args) or "no arguments"
        kw = ", ".join(f"{k.arg} set to {self.expr(k.value)}"
                       for k in n.keywords if k.arg)
        tail = f", with {kw}" if kw else ""
        return f"call {self.expr(n.func)} with {args}{tail}"

    def _e_Compare(self, n):
        # `x is None` / `x is not None` get their own loud tokens: this is the
        # single most-planted bug shape, and it must not blur into its opposite.
        out = self.expr(n.left)
        for op, cmp in zip(n.ops, n.comparators):
            word = _CMP.get(type(op), "compared-to")
            if isinstance(cmp, ast.Constant) and cmp.value is None:
                word = "IS-NONE" if isinstance(op, ast.Is) else (
                    "IS-NOT-NONE" if isinstance(op, ast.IsNot) else word)
                out = f"{out} {word}"
                continue
            out = f"{out} {word} {self.expr(cmp)}"
        return out

    def _e_BoolOp(self, n):
        joiner = f" {_BOOL.get(type(n.op), 'AND')} "
        return joiner.join(self.expr(v) for v in n.values)

    def _e_UnaryOp(self, n):
        return f"{_UNARY.get(type(n.op), 'unary')} {self.expr(n.operand)}"

    def _e_BinOp(self, n):
        return (f"{self.expr(n.left)} "
                f"{_BIN.get(type(n.op), 'combined-with')} {self.expr(n.right)}")

    def _e_Subscript(self, n):
        return f"{self.expr(n.value)} at index {self.expr(n.slice)}"

    def _e_List(self, n):
        return "a list of " + (", ".join(self.expr(e) for e in n.elts) or "nothing")

    _e_Tuple = _e_List

    def _e_Dict(self, n):
        return "a mapping with keys " + (
            ", ".join(self.expr(k) for k in n.keys if k) or "nothing")

    def _e_Await(self, n):
        return f"await {self.expr(n.value)}"

    def _e_JoinedStr(self, n):
        return "a formatted text"

    def _e_Lambda(self, n):
        return "an inline function"

    def _e_IfExp(self, n):
        return (f"{self.expr(n.body)} when {self.expr(n.test)} "
                f"otherwise {self.expr(n.orelse)}")

    # ---- statements ---- #
    def block(self, body, depth=1) -> List[str]:
        pad = "  " * depth
        out = []
        for st in body:
            for line in self.stmt(st, depth):
                out.append(pad + line if not line.startswith("  ") else line)
        return out

    def stmt(self, n, depth) -> List[str]:
        m = getattr(self, "_s_" + type(n).__name__, None)
        return m(n, depth) if m else [f"do a {type(n).__name__.lower()} step"]

    def _s_If(self, n, d):
        out = [f"if {self.expr(n.test)} then:"] + self.block(n.body, d + 1)
        if n.orelse:
            out += ["otherwise:"] + self.block(n.orelse, d + 1)
        return out

    def _s_Assign(self, n, d):
        tgt = ", ".join(self.expr(t) for t in n.targets)
        return [f"set {tgt} to {self.expr(n.value)}"]

    def _s_AugAssign(self, n, d):
        return [f"increase {self.expr(n.target)} by "
                f"{_BIN.get(type(n.op), 'combining')} {self.expr(n.value)}"]

    def _s_AnnAssign(self, n, d):
        return [f"set {self.expr(n.target)} to {self.expr(n.value)}"]

    def _s_Return(self, n, d):
        return [f"return {self.expr(n.value)}"]

    def _s_Expr(self, n, d):
        return [self.expr(n.value)]

    def _s_For(self, n, d):
        return ([f"for each {self.expr(n.target)} in {self.expr(n.iter)}:"]
                + self.block(n.body, d + 1)
                + (["after the loop finishes:"] + self.block(n.orelse, d + 1)
                   if n.orelse else []))

    _s_AsyncFor = _s_For

    def _s_While(self, n, d):
        return [f"while {self.expr(n.test)}:"] + self.block(n.body, d + 1)

    def _s_Break(self, n, d):
        return ["BREAK out of the loop"]

    def _s_Continue(self, n, d):
        return ["CONTINUE to the next iteration"]

    def _s_Pass(self, n, d):
        return ["do nothing"]

    def _s_Raise(self, n, d):
        return [f"RAISE {self.expr(n.exc)}"]

    def _s_Try(self, n, d):
        out = ["try:"] + self.block(n.body, d + 1)
        for h in n.handlers:
            # WHICH exception is caught is a real bug class (except Exception
            # narrowed to except ValueError), so name it rather than say "on
            # error".
            out += [f"CATCHING {self.expr(h.type) if h.type else 'ANY-EXCEPTION'}:"]
            out += self.block(h.body, d + 1)
        if n.orelse:
            out += ["if nothing was raised:"] + self.block(n.orelse, d + 1)
        if n.finalbody:
            out += ["finally, always:"] + self.block(n.finalbody, d + 1)
        return out

    def _s_With(self, n, d):
        items = ", ".join(self.expr(i.context_expr) for i in n.items)
        return [f"using {items}:"] + self.block(n.body, d + 1)

    _s_AsyncWith = _s_With

    def _s_Assert(self, n, d):
        return [f"ASSERT {self.expr(n.test)}"]

    def _s_Delete(self, n, d):
        return [f"delete {', '.join(self.expr(t) for t in n.targets)}"]

    def _s_Import(self, n, d):
        return [f"import {', '.join(a.name for a in n.names)}"]

    def _s_ImportFrom(self, n, d):
        return [f"from {n.module or '.'} import "
                f"{', '.join(a.name for a in n.names)}"]

    def _s_FunctionDef(self, n, d):
        return [f"define a nested function {self.s.token(n.name)}"]

    _s_AsyncFunctionDef = _s_FunctionDef

    def _s_ClassDef(self, n, d):
        return [f"define a nested class {self.s.token(n.name)}"]


def render_function(fn, sym: SymbolDict, qname: str, path: str) -> Unit:
    r = Renderer(sym)
    args = [a.arg for a in fn.args.args] + [a.arg for a in fn.args.kwonlyargs]
    for a in args:
        r.seen.append(a)
    # The header rides on EVERY window, so what goes in it is what the embedder
    # sees for every chunk. The file path is free domain signal that was being
    # thrown away: the symptom says "music player" and the path literally says
    # `components/volumio/media_player.py`. Same for the enclosing class.
    where = split_identifier(
        os.path.splitext(path.replace("\\", "/"))[0].replace("/", " "))
    cls = qname.rsplit(".", 1)[0] if "." in qname else ""
    ctx = f"in {where}" + (f", class {sym.token(cls.split('.')[-1])}" if cls else "")
    head = (f"{'an async ' if isinstance(fn, ast.AsyncFunctionDef) else 'a '}"
            f"function {sym.token(fn.name)}"
            + (f" taking {', '.join(sym.token(a) for a in args)}"
               if args else " taking no arguments") + ":")
    doc = ast.get_docstring(fn)
    body = fn.body[1:] if doc else fn.body
    lines = [head]
    if doc:
        lines.append(f"  its purpose: {' '.join(doc.split())[:200]}")
    lines += r.block(body, 1)
    r.seen.append(fn.name)
    return Unit(qname=qname, file=path, line=fn.lineno,
                end_line=getattr(fn, "end_lineno", fn.lineno),
                english="\n".join(lines),
                symbols=sorted(set(r.seen)), context=ctx)


def units_for_source(src: str, path: str, sym: SymbolDict) -> List[Unit]:
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []                       # unparseable file contributes nothing

    out: List[Unit] = []

    def walk(node, prefix=""):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                walk(child, f"{prefix}{child.name}.")
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.append(render_function(child, sym, prefix + child.name, path))
                walk(child, f"{prefix}{child.name}.")

    walk(tree)
    return out


#: Longest rendered data value kept for one unit. A generated constants table
#: can be megabytes; past a point it stops describing anything.
_MAX_DATA_CHARS = 1500


def data_units_for_source(src: str, path: str, sym: SymbolDict) -> List[Unit]:
    """Module-level DATA as retrievable units.

    Measured on ha_core: `shelly/binary_sensor.py` is 577 lines and produced
    FOURTEEN units, because `units_for_source` walks only ClassDef/FunctionDef.
    Everything a user would actually type lives in the other 563 lines --
    `calibration`, `blutrv`, `flood`, `moisture`, `not_calibrated` -- sitting in
    module-level description tables. The file gate indexes raw file text so it
    sees those words; the ranker never did.

    That is the vocabulary gap that made the twins unsolvable. `__init__` of
    `RpcBluTrvBinarySensor` shares no word with "my shelly TRV calibration
    sensor shows a problem"; the description that binds that class to the
    calibration entity shares five. Indexing the data makes the words the user
    says retrievable, without any graph.

    A dict of string keys is split ENTRY BY ENTRY -- one description should be
    one retrievable thing, not a 300-line blob whose signal is averaged away
    exactly like a long function's.
    """
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    out: List[Unit] = []
    r = Renderer(sym)

    def emit(name: str, key: Optional[str], node, lineno: int) -> None:
        try:
            body = r.expr(node)
        except Exception:
            return
        if len(body) > _MAX_DATA_CHARS:
            body = body[:_MAX_DATA_CHARS] + " …"
        label = split_identifier(name)
        head = (f"the data {label} entry {split_identifier(key)}:"
                if key else f"the data {label}:")
        out.append(Unit(
            qname=f"{name}[{key}]" if key else name,
            file=path, line=lineno,
            end_line=getattr(node, "end_lineno", lineno),
            english=f"{head}\n  {body}",
            symbols=[], context=f"in {split_identifier(os.path.splitext(path)[0].replace('/', ' '))}"))

    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and stmt.targets:
            tgt, value = stmt.targets[0], stmt.value
        elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
            tgt, value = stmt.target, stmt.value
        else:
            continue
        if not isinstance(tgt, ast.Name):
            continue
        # Scalars describe nothing on their own; tables and constructed
        # objects are where the vocabulary is.
        if not isinstance(value, (ast.Dict, ast.List, ast.Tuple, ast.Call)):
            continue
        if isinstance(value, ast.Dict) and value.keys:
            rich = 0
            for k, v in zip(value.keys, value.values):
                if isinstance(k, ast.Constant) and isinstance(k.value, str) \
                        and isinstance(v, (ast.Call, ast.Dict, ast.List)):
                    emit(tgt.id, k.value, v, getattr(v, "lineno", stmt.lineno))
                    rich += 1
            if rich:
                continue
        emit(tgt.id, None, value, stmt.lineno)
    return out


SKIP_DIRS = (".git", "__pycache__", ".venv", "venv", "node_modules", ".aeve",
             "build", "dist", ".tox", ".mypy_cache", ".pytest_cache", ".idea")

_RESERVED_DEVICE = frozenset(
    {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)})


_TEST_RE = re.compile(r"(^|[\\/])(tests?|testing)([\\/]|$)|(^|[\\/])(test_|conftest)",
                     re.IGNORECASE)


def walk_python(root: str, skip_tests: bool = False) -> List[str]:
    """Every .py file under `root`.

    `skip_tests` drops test files. It is a RECALL TRADE and not a sound filter:
    a bug can live in a fixture. But a user-reported runtime symptom
    ("my shuffle button does nothing") is essentially never located in a test,
    and on ha_core tests are roughly half of what a media-player anchor matches
    -- so this is the cheapest large cut available, and it is off by default so
    it can never silently shrink a corpus you did not ask to shrink.
    """
    if os.path.isfile(root):
        return [root]
    out = []
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in SKIP_DIRS]
        for f in fns:
            if not f.endswith(".py"):
                continue
            if os.path.splitext(f)[0].lower() in _RESERVED_DEVICE:
                continue          # a literal `nul` opens the DEVICE, not a file
            out.append(os.path.join(dp, f))
    return out


def progress(done: int, total: int, label: str, t0: float, width: int = 28):
    """One-line live progress with ETA.

    Every long stage prints one of these. A pipeline that goes silent for
    minutes is indistinguishable from one that has hung -- which is exactly how
    a 17-minute stall reads to whoever is waiting on it.
    """
    import sys
    import time
    total = max(1, total)
    frac = min(1.0, done / total)
    el = time.time() - t0
    eta = (el / frac - el) if frac > 0.02 else 0.0

    # A redirected stream has no cursor to carry back, so \r would write EVERY
    # frame into the file and bury the actual result in tens of thousands of
    # bar lines. Piped: occasional plain milestones. Terminal: a live bar.
    if not sys.stdout.isatty():
        pct = int(frac * 100)
        last = getattr(progress, "_last", -1)
        if pct >= last + 10 or done >= total:
            progress._last = pct if done < total else -1
            print(f"  {pct:3d}%  {done}/{total} {label}  ({el:.1f}s"
                  + (f", ~{eta:.0f}s left" if eta > 1 and done < total else "")
                  + ")", flush=True)
        return

    filled = int(width * frac)
    sys.stdout.write(
        f"\r  [{'#' * filled}{'.' * (width - filled)}] {frac * 100:5.1f}%  "
        f"{done}/{total} {label}  {el:5.1f}s elapsed"
        + (f", ~{eta:4.0f}s left" if eta > 1 else "") + "   ")
    sys.stdout.flush()
    if done >= total:
        sys.stdout.write("\n")
        sys.stdout.flush()


def _render_binary() -> Optional[str]:
    here = os.path.dirname(os.path.abspath(__file__))
    for c in (os.path.join(here, "c2e_render", "target", "release", "c2e_render.exe"),
              os.path.join(here, "c2e_render", "target", "release", "c2e_render"),
              os.path.join(here, "c2e_render.exe"),
              os.path.join(here, "c2e_render")):
        if os.path.isfile(c):
            return c
    return None


def build_index_rust(root: str, only_files: Optional[List[str]] = None,
                     verbose: bool = True,
                     include_data: bool = True) -> Optional[Tuple[List[Unit], SymbolDict]]:
    """Render via the Rust binary, or None if it is unavailable/unusable.

    Verified byte-identical to the Python renderer on 37,964 units across 2,000
    real files -- text, context AND line numbers -- by c2e_check.py. Do not
    change either renderer without re-running that: the chunk text is the
    embedding-cache key, so a one-character drift silently re-embeds the repo,
    and the line number is what a human opens.

    Falls back to Python rather than half-working: a partial render would look
    like a corpus with holes in it, which is indistinguishable from a bug in
    retrieval.
    """
    import json as _json
    import subprocess
    exe = _render_binary()
    if not exe or not os.path.isdir(root):
        return None
    # Hand it the exact file list when we have one. Rendering the whole tree and
    # filtering afterwards means every gated query re-renders the entire repo --
    # 18k files to use 400 of them, on every case.
    cmd, feed = [exe, root], None
    if only_files is not None:
        cmd += ["--files", "-"]
        feed = "\n".join(only_files)
    try:
        # encoding is explicit: `text=True` alone decodes with the LOCALE codec,
        # which on Windows is cp1252 and dies on the first non-Latin-1 byte in a
        # string literal ("can't decode byte 0x90"). The subprocess emits UTF-8.
        proc = subprocess.run(cmd, input=feed, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=1800)
    except Exception as exc:
        _logger.warning("c2e_render failed (%s); using the Python renderer", exc)
        return None
    if proc.returncode != 0 or not proc.stdout:
        _logger.warning("c2e_render exit %s; using the Python renderer",
                        proc.returncode)
        return None
    # Which files rustpython could not parse. ha_core hits 21 in 500 -- 4% of
    # the corpus contributing NO units, with nothing but a stderr line to say
    # so. c2e_check saw it ("only in python: 149") and printed that the Python
    # renderer would be used instead, but nothing enforced that: the next run
    # called build_index, got Rust, and lost those files again. A checker whose
    # verdict changes no behaviour is a comment.
    failed: List[str] = []
    for line in (proc.stderr or "").splitlines():
        t = line.strip()
        if t.startswith("parse-fail "):
            rel = t[len("parse-fail "):].split(":", 1)[0].strip()
            if rel:
                failed.append(rel)
        elif "failed to parse" in t and not t.endswith("0 file(s) failed to parse"):
            if verbose:
                print(f"      {t}", flush=True)

    sym = SymbolDict("words")
    units: List[Unit] = []
    for line in proc.stdout.splitlines():
        try:
            d = _json.loads(line)
        except ValueError:
            continue
        units.append(Unit(qname=d["qname"], file=d["file"], line=d["line"],
                          end_line=d["end_line"], english=d["english"],
                          symbols=[], context=d["context"]))

    # DO NOT TRUST THE BINARY TO BE THE ONE THIS FILE WAS WRITTEN AGAINST.
    # A c2e_render built before `--files -` existed parses the flag into its
    # catch-all, never reads stdin, and walks the WHOLE ROOT -- so the caller
    # asks for 400 files, is told "400 files", and silently gets all 122,792
    # functions in the repo. Nothing errors. The file gate becomes a no-op, the
    # embed stage costs 100x what it should, and the only visible symptom is
    # that every case reports the same unit count. That is exactly what
    # happened, for a whole 20-case run.
    #
    # So the contract is CHECKED, not assumed: if we handed it a file list, the
    # output must not contain a file that was not on it.
    # GAP-FILL what rustpython could not parse, with the Python renderer that
    # can. `ast` is the reference implementation of the grammar and rustpython
    # 0.4 lags it, so newer syntax parses in one and not the other. Rendering
    # those few files in Python costs milliseconds and turns a silent 4% hole
    # into full coverage; the two renderers are byte-identical on everything
    # they both accept (c2e_check), so the corpus stays homogeneous.
    if failed:
        rootdir = os.path.abspath(root)
        fixed, broken = 0, []
        for rel in failed:
            full = os.path.join(rootdir, rel.replace("/", os.sep))
            try:
                with open(full, "r", encoding="utf-8", errors="replace") as fh:
                    src = fh.read()
            except OSError:
                continue
            try:
                ast.parse(src)
            except SyntaxError as exc:
                # Neither parser accepts it, so this is not a rustpython gap --
                # the FILE is broken. Say so loudly: it contributes no units, so
                # a bug living here can never be retrieved, and no amount of
                # model or gate tuning will surface it. On ha_core this caught
                # `except (A, B):` rewritten to `except A, B:` across ~21 files
                # in the first 500 -- Python 2 syntax, invisible to everything,
                # and it had been silently capping recall the entire time.
                broken.append(f"{rel}:{exc.lineno} {exc.msg}")
                continue
            units.extend(units_for_source(src, rel.replace(os.sep, "/"), sym))
            fixed += 1
        if verbose and fixed:
            print(f"      gap-filled {fixed} file(s) rustpython could not parse",
                  flush=True)
        if broken:
            print(f"      {len(broken)} FILE(S) DO NOT PARSE AT ALL and "
                  f"contribute nothing to the corpus:", flush=True)
            for b in broken[:5]:
                print(f"        {b}", flush=True)
            if len(broken) > 5:
                print(f"        ... and {len(broken) - 5} more", flush=True)
            _logger.warning("%d unparseable file(s) in %s", len(broken), root)

    # Module-level DATA, which the Rust renderer does not produce -- it walks
    # declarations. Re-parsing in Python costs an ast.parse per file, which at
    # ~280 files/sec is a second or two for a gated slice and is worth it: on
    # ha_core it is the difference between indexing 14 units of a 577-line file
    # and indexing 40, including every word a user would actually type.
    if include_data and units:
        import time as _t
        _t0 = _t.time()
        rootdir = os.path.abspath(root)
        ndata = 0
        # EVERY requested file, not just the ones that yielded a function.
        # Iterating `{u.file for u in units}` meant a file with NO functions --
        # const.py, a pure description table -- produced no Rust unit, so it
        # never reached this loop and lost its data units too. The doctor caught
        # it: "86 unit(s) the production path LOSES", e.g. const.py::LOGGER.
        # Those files are exactly the ones data units exist for.
        # `os.path.relpath(f, root)` for BOTH, and never mix an absolute
        # rootdir with a relative file list -- that produced paths like
        # "ha_core/homeassistant/..." against units keyed "homeassistant/...",
        # so nothing matched and the loss went from 86 to 228.
        src_files = only_files if only_files is not None else walk_python(root)
        rels = sorted({os.path.relpath(f, root).replace(os.sep, "/")
                       for f in src_files})
        for rel in rels:
            full = os.path.join(rootdir, rel.replace("/", os.sep))
            try:
                with open(full, "r", encoding="utf-8", errors="replace") as fh:
                    got = data_units_for_source(fh.read(), rel, sym)
            except OSError:
                continue
            units.extend(got)
            ndata += len(got)
        if verbose and ndata:
            print(f"      + {ndata} module-level data unit(s) in "
                  f"{_t.time() - _t0:.1f}s", flush=True)

    # Deterministic order. The renderer hands work to N threads off an atomic
    # counter, so units come back in completion order -- which varies run to
    # run. Nothing downstream should depend on corpus order, but ties do: the
    # same eval scored the same bug at lexical rank 13 and 14 on consecutive
    # identical runs. An eval whose numbers move without an input change cannot
    # tell you whether a change helped.
    units.sort(key=lambda u: (u.file, u.line, u.qname))

    if only_files is not None and units:
        want = {os.path.normcase(os.path.abspath(p)) for p in only_files}
        rootdir = os.path.abspath(root)
        stray = None
        for u in units:
            full = os.path.normcase(os.path.abspath(
                u.file if os.path.isabs(u.file) else os.path.join(rootdir, u.file)))
            if full not in want:
                stray = u.file
                break
        if stray is not None:
            print(f"  c2e_render ignored --files (rendered {len(units)} units "
                  f"including {stray!r}, which was not in the {len(only_files)} "
                  f"requested). The binary is STALE -- rebuild it with "
                  f"`cargo build --release` in c2e_render. Using the Python "
                  f"renderer for this run.", flush=True)
            _logger.warning("stale c2e_render: --files not honoured")
            return None
    return (units, sym) if units else None


def build_index(root: str, mode: str = "words",
                only_files: Optional[List[str]] = None,
                verbose: bool = True,
                use_rust: bool = True,
                include_data: bool = True) -> Tuple[List[Unit], SymbolDict]:
    import time
    if use_rust and mode == "words" and not os.path.isfile(root):
        fast = build_index_rust(root, only_files, verbose,
                                include_data=include_data)
        if fast is not None:
            if verbose:
                print(f"  rendered {len(fast[0])} function(s) via c2e_render",
                      flush=True)
            return fast

    sym = SymbolDict(mode)
    units: List[Unit] = []
    unparseable: List[str] = []
    files = only_files if only_files is not None else walk_python(root)
    isdir = os.path.isdir(root)
    t0 = time.time()
    n = len(files)
    step = max(1, n // 200)
    for i, f in enumerate(files, 1):
        try:
            with open(f, "r", encoding="utf-8", errors="replace") as fh:
                src = fh.read()
        except OSError:
            continue
        # FORWARD SLASHES, ALWAYS. `os.path.relpath` yields backslashes on
        # Windows while the Rust renderer emits "/", so the same function had
        # two different `file` values depending on which renderer ran. Anything
        # comparing paths -- the eval's ground-truth lookup above all -- then
        # matched with one and silently missed with the other, which is exactly
        # how a whole run reported "LOST AT RENDER" for files that had rendered
        # perfectly. The rendered TEXT already normalises (see `render_function`),
        # so this changes no chunk and invalidates no cache.
        rel = os.path.relpath(f, root) if isdir else f
        relp = rel.replace(os.sep, "/")
        got = units_for_source(src, relp, sym)
        if include_data:
            units += data_units_for_source(src, relp, sym)
        # A file with `def` in it that yields no units did not parse. Silence
        # here means an unparseable file is indistinguishable from an empty one,
        # and a bug inside it is simply unreachable -- forever, invisibly.
        if not got and "def " in src:
            try:
                ast.parse(src)
            except SyntaxError as exc:
                unparseable.append(f"{rel}:{exc.lineno} {exc.msg}")
        units += got
        if verbose and n > 200 and (i % step == 0 or i == n):
            progress(i, n, "files parsed", t0)
    if unparseable:
        print(f"      {len(unparseable)} FILE(S) DO NOT PARSE and contribute "
              f"nothing to the corpus:", flush=True)
        for b in unparseable[:5]:
            print(f"        {b}", flush=True)
        if len(unparseable) > 5:
            print(f"        ... and {len(unparseable) - 5} more", flush=True)
        _logger.warning("%d unparseable file(s) in %s", len(unparseable), root)
    return units, sym


# --------------------------------------------------------------------------- #
# PREFILTER — never render or embed a file that cannot contain the answer.
#
# Embedding a whole repo is fine at 500 functions and absurd at 50k files. The
# only thing that scales is: shrink the file set with checks that cost
# microseconds, THEN pay the neural net on what survives.
#
# The filters are split into two tiers, and the difference matters:
#
#   SOUND    — dropping these cannot lose the answer, by construction.
#              Not a .py file. Does not parse (contributes no units either way).
#              Defines no functions. A Windows device node.
#
#   LEXICAL  — an FTS5 gate: keep files mentioning at least one anchor term.
#              This is a RECALL TRADE, not a proof. A file can hold the bug and
#              share no vocabulary with the symptom, and hard-gating on exactly
#              this is the bug that made the old vector rank a no-op (it could
#              only re-rank lexical survivors, so it could never surface the
#              lexically-disjoint function it existed to find).
#
# So the gate is generous (anchors are expanded, identifiers are split, matching
# is prefix-based) and it always REPORTS what it dropped. `--no-gate` turns it
# off to measure exactly what it costs you. Never trust a filter you have not
# measured the recall loss of.
# --------------------------------------------------------------------------- #
#: Only the first N bytes of a file are tokenised for the gate. Generated and
#: vendored blobs (a 2 MB constants table) otherwise dominate the index build
#: while carrying almost no signal. This IS a recall trade -- an anchor that
#: appears only past the cap will not gate that file in -- so it is stated
#: rather than hidden. Raise it if a gate miss ever traces back here.
_MAX_SCAN_BYTES = 512 * 1024

_STOP = {
    "the", "a", "an", "is", "are", "was", "were", "it", "its", "i", "my", "me",
    "and", "or", "but", "of", "to", "in", "on", "at", "for", "with", "from",
    "this", "that", "these", "those", "when", "then", "than", "as", "by", "be",
    "been", "do", "does", "doesn", "don", "not", "no", "so", "if", "else",
    "instead", "like", "acts", "act", "anything", "something", "get", "set",
    "shows", "show", "seems", "always", "never", "one", "some", "any", "all",
    "should", "would", "could", "will", "have", "has", "had", "you", "your",
    "there", "here", "what", "which", "how", "why", "very", "just", "only",
}


def anchors_from(text: str, extra: Optional[List[str]] = None) -> List[str]:
    """Content words from a symptom, split and lowercased, stopwords removed."""
    words = re.findall(r"[A-Za-z][A-Za-z0-9_]+", text or "")
    out = set()
    for w in words:
        for piece in split_identifier(w).split():
            if len(piece) > 2 and piece not in _STOP:
                out.add(piece)
    for e in (extra or []):
        for piece in split_identifier(e).split():
            if piece:
                out.add(piece)
    return sorted(out)


class FileGate:
    """SQLite FTS5 index over identifier-split file text, built incrementally.

    Files are indexed by their SPLIT tokens, so `_attr_shuffle` is findable as
    `shuffle` -- indexing raw source would miss exactly the identifiers that
    matter. Rebuild cost is paid once; mtime+size decides what to re-read.
    """

    #: Bumped whenever the schema changes, so an old .db is rebuilt instead of
    #: being queried with assumptions that no longer hold.
    SCHEMA = 2

    def __init__(self, db_path: str):
        import sqlite3
        self.path = db_path
        self.db = sqlite3.connect(db_path)
        #: token -> FTS rowids, and the (files, files-with-functions) counts.
        #: Both are invalidated by `sync`, which is the only writer.
        self._post_cache: Dict[str, List[int]] = {}
        self._stats: Optional[Tuple[int, int]] = None
        # Defaults are tuned for durability across a crash. This is a derived
        # cache -- if it is lost, it rebuilds -- so trade that for write speed.
        for pragma in ("journal_mode=WAL", "synchronous=OFF",
                       "temp_store=MEMORY", "cache_size=-65536"):
            self.db.execute(f"PRAGMA {pragma}")

        # Rebuild when the schema does not match. Do NOT trust user_version
        # alone: a database written before that pragma was set reports 0, and
        # `if ver and ...` then skips the rebuild, leaving the old table in
        # place for `CREATE TABLE IF NOT EXISTS` to quietly accept -- which is
        # exactly how this raised `no such column: rowid_fts` instead of
        # migrating. Ask the table what columns it actually has.
        ver = list(self.db.execute("PRAGMA user_version"))[0][0]
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(meta)")}
        stale = (cols and "rowid_fts" not in cols) or (ver != self.SCHEMA and cols)
        if stale:
            self.db.executescript("DROP TABLE IF EXISTS meta;"
                                  "DROP TABLE IF EXISTS ftext;")
            self.db.commit()
        # `rowid` is the FTS5 row this path occupies. Deleting by rowid is O(1);
        # deleting by an UNINDEXED column scans the ENTIRE fts table, which made
        # the first build quadratic -- 18,468 files went 4s for the first 1,700
        # and 63s for a later 1,800, because every delete re-scanned everything
        # inserted so far. That was the whole cost; no model had even loaded.
        self.db.execute("CREATE TABLE IF NOT EXISTS meta("
                        "path TEXT PRIMARY KEY, mtime REAL, size INTEGER, "
                        "nfunc INTEGER, rowid_fts INTEGER)")
        # Without this index the join below is a full scan of `meta` per FTS
        # hit: 20k hits x 114k rows is billions of comparisons, and it presents
        # as the query simply never returning. Same shape as the DELETE-by-
        # unindexed-column bug that made the first gate build quadratic.
        self.db.execute("CREATE INDEX IF NOT EXISTS meta_fts "
                        "ON meta(rowid_fts)")
        self.db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS ftext USING fts5("
                        "body, tokenize='unicode61')")
        self.db.execute(f"PRAGMA user_version={self.SCHEMA}")
        self.db.commit()

    def _path_index(self) -> Dict[str, set]:
        """token -> rowids whose PATH contains it. Built once, kept in memory.

        THE FILE GATE HAS NEVER INDEXED THE PATH EITHER. `_tokenise` reads the
        file's source and nothing else, so `components/hardware/__init__.py` is
        indistinguishable from the ~330 other files that happen to say the word
        "hardware" somewhere in their body. That is the same defect the Rust
        extractor had one level down, and it has the same consequence: the one
        signal that says what a file IS about is invisible to the stage that
        decides whether to keep it.

        It cannot be fixed by adding path words to `_tokenise`. The target
        ALREADY matches `hardware` from its body -- an anchor is scored once,
        so a duplicate token adds nothing. The path has to be a STRONGER
        signal, not another copy of the same one.

        15,831 rows, split once, ~10ms. Cheaper than the query it serves.
        """
        if getattr(self, "_pidx", None) is not None:
            return self._pidx
        idx: Dict[str, set] = {}
        for rid, path in self.db.execute(
                "SELECT rowid_fts, path FROM meta WHERE rowid_fts IS NOT NULL"):
            rel = str(path).replace("\\", "/")
            rel = rel[:-3] if rel.endswith(".py") else rel
            for seg in rel.split("/"):
                for piece in split_identifier(seg).split():
                    if len(piece) > 1:
                        idx.setdefault(piece, set()).add(rid)
        self._pidx = idx
        return idx

    @staticmethod
    def _tokenise(src: str) -> str:
        # Dedupe the words FIRST. A real source file has ~6 occurrences per
        # distinct identifier (measured on executor.py: 15,977 occurrences,
        # 2,680 unique), and splitting each occurrence separately did that work
        # six times over. Combined with the lru_cache on split_identifier, the
        # repo-wide cost collapses to one split per distinct identifier ever.
        toks = set()
        for w in set(_WORD_RE.findall(src)):
            toks.add(w.lower())
            for piece in split_identifier(w).split():
                if len(piece) > 1:
                    toks.add(piece)
        return " ".join(sorted(toks))

    def sync(self, files: List[str], verbose: bool = True) -> Tuple[int, int]:
        """Index new/changed files. Returns (indexed, skipped_unchanged)."""
        import time
        cur = self.db.cursor()
        known = {r[0]: (r[1], r[2], r[3]) for r in cur.execute(
            "SELECT path, mtime, size, rowid_fts FROM meta")}
        done = skipped = 0
        t0 = time.time()
        n = len(files)
        step = max(1, n // 100)

        pending_meta = []
        for seen, f in enumerate(files, 1):
            if verbose and n > 200 and (seen % step == 0 or seen == n):
                progress(seen, n, "files gated", t0)
            try:
                st = os.stat(f)
            except OSError:
                continue
            prev = known.get(f)
            if prev and abs(prev[0] - st.st_mtime) < 1e-6 and prev[1] == st.st_size:
                skipped += 1
                continue
            try:
                with open(f, "r", encoding="utf-8", errors="replace") as fh:
                    src = fh.read(_MAX_SCAN_BYTES)
            except OSError:
                continue
            # SOUND filter: no `def` at all means no unit can come from here.
            nfunc = len(re.findall(r"^\s*(?:async\s+)?def\s", src, re.M))
            # Delete by ROWID, not by a scanned column -- and only when this
            # path was actually indexed before. On a first build (the expensive
            # case) that is zero deletes.
            if prev and prev[2]:
                cur.execute("DELETE FROM ftext WHERE rowid = ?", (prev[2],))
            rid = None
            if nfunc:
                cur.execute("INSERT INTO ftext(body) VALUES(?)",
                            (self._tokenise(src),))
                rid = cur.lastrowid
            pending_meta.append((f, st.st_mtime, st.st_size, nfunc, rid))
            done += 1
            if len(pending_meta) >= 2000:
                cur.executemany("INSERT OR REPLACE INTO meta VALUES(?,?,?,?,?)",
                                pending_meta)
                pending_meta.clear()
                self.db.commit()
        if pending_meta:
            cur.executemany("INSERT OR REPLACE INTO meta VALUES(?,?,?,?,?)",
                            pending_meta)
        self.db.commit()
        if done:                      # the index moved; memoised reads are stale
            self._post_cache.clear()
            self._stats = None
        return done, skipped

    def _posting(self, token: str) -> List[int]:
        """FTS rowids containing `token`, memoised for this gate instance.

        Rowids, not paths, and no join. The join was doing an index lookup into
        `meta` and building a Python string for EVERY hit -- 20k allocations per
        anchor -- only for the scorer to throw all but `cap` of them away. The
        path is now fetched once, for the survivors, at the end.

        Memoising also collapses what used to be two full traversals of every
        posting list per query: `select_anchors` walked them to count document
        frequency and `candidates_ranked` walked them again to score. Same
        answer, half the reads.
        """
        if not token.isalnum():
            return []
        hit = self._post_cache.get(token)
        if hit is None:
            try:
                hit = [r[0] for r in self.db.execute(
                    "SELECT rowid FROM ftext WHERE ftext MATCH ?",
                    (f'"{token}"*',))]
            except Exception:
                hit = []
            self._post_cache[token] = hit
        return hit

    def _paths_for(self, token: str) -> List[str]:
        rids = self._posting(token)
        return self._paths_of(rids)

    def _paths_with_rid(self, rowids: List[int]) -> List[Tuple[int, str]]:
        """(rowid, path) for the rowids that have a `meta` row.

        `meta_fts` makes each lookup O(log n), and this is only ever called on
        the capped survivor set -- not on every hit, which is what the old join
        inside `_paths_for` did.
        """
        if not rowids:
            return []
        self.db.execute("CREATE TEMP TABLE IF NOT EXISTS want_rid("
                        "r INTEGER PRIMARY KEY)")
        self.db.execute("DELETE FROM want_rid")
        self.db.executemany("INSERT OR IGNORE INTO want_rid VALUES(?)",
                            [(r,) for r in rowids])
        return [(r[0], r[1]) for r in self.db.execute(
            "SELECT m.rowid_fts, m.path FROM want_rid w "
            "JOIN meta m ON m.rowid_fts = w.r")]

    def _paths_of(self, rowids: List[int]) -> List[str]:
        """Paths for FTS rowids, in the order given."""
        by_rid = dict(self._paths_with_rid(rowids))
        return [by_rid[r] for r in rowids if r in by_rid]

    def candidates_ranked(self, anchors: List[str], cap: int = 1200,
                          verbose: bool = True, reserve_df: float = 0.05,
                          reserve_frac: float = 0.5,
                          path_weight: float = 1.0) -> List[str]:
        """Rank files by summed anchor rarity, keep the top `cap`.

        Why not a plain OR: filtering anchors one at a time by document
        frequency bounds each TERM but not their UNION. Six anchors at ~14% of
        files each, barely overlapping, still select ~86% of the repo -- which
        is precisely what happened here (15,831 of 18,468 kept, twice).

        So the gate is a RANKED SHORTLIST with a hard cap instead of a boolean
        filter. Downstream cost becomes a number you choose rather than a number
        the vocabulary happens to produce. A file scores the summed IDF of the
        anchors it contains, so matching two rare anchors beats matching one
        common one -- the media_player file that mentions both `shuffle` and
        `repeat` outranks the thousand files that merely say `media`.

        This is a recall trade and it is a real one: the answer can sit at rank
        cap+1. `--max-files 0` lifts the cap, and `--no-gate` removes the gate
        entirely, so the cost is measurable rather than assumed.
        """
        import heapq
        import math
        total = max(1, self.stats()[1])
        # Scored on integer rowids. The previous version keyed both dicts by
        # PATH, so every one of the ~20k hits per anchor cost a `meta` lookup
        # and a Python string before the scorer could even decide it was not in
        # the top `cap`.
        score: Dict[int, float] = {}
        hits: Dict[int, int] = {}
        idfs: Dict[str, float] = {}
        pathhit: Dict[str, set] = {}
        pidx = self._path_index() if path_weight else {}
        for t in anchors:
            post = self._posting(t)
            if not post:
                continue
            idf = math.log(total / len(post)) + 1.0
            idfs[t] = idf
            # A PATH MATCH IS A DIFFERENT KIND OF EVIDENCE from a body match.
            # `homeassistant/components/hardware/__init__.py` does not merely
            # mention hardware; it IS the hardware component. Weighting the two
            # the same is what let 330 files that say the word once outrank the
            # file the word names.
            #
            # path_weight is a judgement call and UNMEASURED. 1.0 doubles the
            # anchor's contribution for a path match; 0.0 restores the old
            # behaviour exactly, so it is an ablation rather than an assumption.
            ph = pidx.get(t, ()) if path_weight else ()
            for r in post:
                score[r] = score.get(r, 0.0) + idf
                hits[r] = hits.get(r, 0) + 1
                if r in ph:
                    score[r] += idf * path_weight
                    pathhit.setdefault(t, set()).add(r)
        if not score:
            return []
        n_matched = len(score)

        # RESERVATION FOR SPECIFIC ANCHORS.
        #
        # Summed IDF rewards BREADTH. On ha_core that meant
        #   returns + object + real + wrong  =  15.8
        #   insteon                          =   6.8
        # so four near-useless words outranked the single word naming the
        # component, and the file holding the bug missed the top 400 despite
        # containing the one anchor that identifies it. All three surviving
        # recall losses were this, and only this.
        #
        # The fix is not a different weighting -- any additive score has the
        # same failure, because breadth is unbounded and specificity is not.
        # A rare anchor instead gets GUARANTEED slots: its files are admitted
        # round-robin with the other rare anchors before the general ranking
        # spends the budget. `insteon` matches 47 files and `shelly` 63, so the
        # guarantee is cheap; the reservation is capped anyway so a junk rare
        # token cannot take the whole gate.
        reserved: List[int] = []
        if cap and reserve_frac > 0:
            budget = max(1, int(cap * reserve_frac))
            # An anchor is worth GUARANTEEING when guaranteeing it is cheap:
            # its whole posting list fits inside the reservation budget. That is
            # the property that matters, and it needs no tuned percentage --
            # a fixed df threshold got this wrong immediately, because 1% of a
            # small repo and 1% of ha_core are different kinds of number.
            # `insteon` (47 files) and `shelly` (63) fit; `object` (1,916) does
            # not and must never be guaranteed.
            # Eligibility is about whether an anchor is SPECIFIC, not whether
            # its whole posting list happens to fit. Requiring it to fit made
            # the rule all-or-nothing and lost `hardware/__init__.py`: the
            # target matched only `hardware`, which covers 332 files against a
            # 200-slot budget, so it got no guarantee whatsoever. The
            # round-robin below already admits each anchor's HIGHEST-SCORING
            # files first and stops at the budget, so a 332-file anchor simply
            # contributes its best ones -- partial insurance, which is what was
            # wanted. The df ceiling is what keeps `enabled` (1,883 files) out.
            ceiling = max(budget, int(reserve_df * total))
            spec = sorted((t for t in anchors
                           if 0 < len(self._posting(t)) <= ceiling),
                          key=lambda t: len(self._posting(t)))
            if spec:
                # ORDER INSIDE A RESERVED POOL BY SHARE, NOT BY TOTAL SCORE.
                #
                # This sorted each rare anchor's pool by `-score[r]` -- the
                # SAME summed-IDF score the reservation exists to work around.
                # The consequence was that the reservation systematically
                # sorted its own beneficiary last:
                #
                #   threshold/__init__.py matched ONLY `threshold`, score 5.35.
                #   Every other threshold file that also happened to contain
                #   `item` or `extra` scored higher, so the target sat below
                #   rank 50 in `threshold`'s own 206-file pool and the
                #   guarantee never reached it.
                #
                # Three of the four vague-run file-gate losses were exactly
                # this, and all three matched their component name.
                #
                # `share` is how much of a file's whole score comes from THIS
                # rare anchor. A file that matches only `threshold` scores 1.0
                # and goes to the front; a file that matches it incidentally
                # while scoring on four common words scores near 0 and stays
                # where the general ranking already handles it well. That is
                # the right division of labour: the general pool is good at
                # multi-anchor files, so the reservation should cover the
                # single-rare-anchor files it structurally cannot reach.
                # PATH FIRST, then share. Share alone is not enough: among
                # the 332 files containing the word `hardware`, most mention it
                # once and nothing else from the query, so they ALL score share
                # 1.0 and the tie fell to rowid -- insertion order, which is to
                # say chance. The target sat somewhere in that arbitrary run
                # and the guarantee never reached it. Both remaining file-gate
                # losses were exactly this, and both targets have their anchor
                # in the PATH:
                #     components/hardware/__init__.py   <- `hardware`
                #     components/threshold/__init__.py  <- `threshold`
                def _pool(t):
                    w = idfs.get(t, 0.0)
                    ph = pathhit.get(t, ())
                    return iter(sorted(
                        self._posting(t),
                        key=lambda r: (0 if r in ph else 1,
                                       -(w / score[r]) if score[r] else 0.0,
                                       -score[r], r)))
                pools = [_pool(t) for t in spec]
                taken = set()
                while len(reserved) < budget:
                    drained = 0
                    for it in pools:
                        if len(reserved) >= budget:
                            break
                        nxt = next((x for x in it if x not in taken), None)
                        if nxt is None:
                            drained += 1
                            continue
                        taken.add(nxt)
                        reserved.append(nxt)
                    if drained == len(pools):
                        break
                if verbose and reserved:
                    print(f"      reserved {len(reserved)} slot(s) for "
                          f"{len(spec)} specific anchor(s): "
                          f"{', '.join(spec[:5])}"
                          f"{' …' if len(spec) > 5 else ''}")

        if not cap or n_matched <= cap:
            rids = list(score)
        else:
            # Find the cut-off score with a bounded heap -- O(n log cap) on
            # integers instead of O(n log n) on the whole match set -- then keep
            # everything at or above it. Ties at the boundary are all carried
            # through so the final ordering can still break them BY PATH, which
            # is what the sort did before. Rowid order would have been cheaper
            # and is not stable: it is insertion order, so re-syncing the index
            # would silently change which tied file makes the cut.
            cut = heapq.nlargest(cap, score.values())[-1]
            rids = [r for r, s in score.items() if s >= cut]
        # The reserved rowids join the candidate set even when their summed
        # score is far below the cut -- that is the whole point of reserving.
        if reserved:
            rids = list(dict.fromkeys(list(reserved) + rids))
        # Pair each path back to ITS rowid. `_paths_of` drops rowids with no
        # `meta` row, so zipping the two lists positionally would silently
        # attach the wrong score to every path after the first such gap.
        found = self._paths_with_rid(rids)
        res_set = set(reserved)
        # Two lists, because the general one gets truncated and the reserved one
        # must not. Truncating the union by score would discard exactly the
        # files the reservation exists to protect -- they are low-scoring by
        # construction, that is why they were being lost.
        res_ranked = sorted(((p, score[r]) for r, p in found if r in res_set),
                            key=lambda kv: (-kv[1], kv[0]))
        gen_ranked = sorted(((p, score[r]) for r, p in found if r not in res_set),
                            key=lambda kv: (-kv[1], kv[0]))
        # The reservation is ADDITIVE, not carved out of the cap.
        #
        # Taking it from the budget shrank the general pool from 400 to 200 and
        # promptly lost `helpers/http.py`, which had been living at rank ~250 --
        # two cases recovered, one destroyed. A guarantee that removes an
        # existing guarantee is not an improvement, it is a trade nobody asked
        # for. So the top `cap` by summed IDF is kept exactly as before and the
        # reserved files are extra: this can only ever add candidates, never
        # remove one the old ranking would have kept.
        #
        # The price is honest and bounded: up to reserve_frac more files
        # rendered per query (400 -> at most 600), and rendering is the cheap
        # stage. It buys the case that no amount of ranking could reach.
        room = len(gen_ranked) if not cap else cap
        if cap and len(gen_ranked) > room:
            if verbose:
                worst = gen_ranked[room][1] if room < len(gen_ranked) else 0.0
                hit_by_path = {p: hits[r] for r, p in found}
                multi = sum(1 for p, _ in gen_ranked[:room] if hit_by_path[p] > 1)
                print(f"      {n_matched} file(s) matched at least one anchor; "
                      f"keeping top {min(room, len(gen_ranked))} by anchor "
                      f"rarity (score >= {worst:.2f}, {multi} match 2+ anchors)"
                      f" + {len(res_ranked)} reserved = "
                      f"{min(room, len(gen_ranked)) + len(res_ranked)}")
            gen_ranked = gen_ranked[:room]
        merged = sorted(res_ranked + gen_ranked, key=lambda kv: (-kv[1], kv[0]))
        return [p for p, _ in merged]

    def candidates(self, anchors: List[str]) -> List[str]:
        """Files mentioning ANY anchor (prefix match, so plurals/suffixes hit)."""
        if not anchors:
            return [r[0] for r in
                    self.db.execute("SELECT path FROM meta WHERE nfunc > 0")]
        q = " OR ".join(f'"{a}"*' for a in anchors if a.isalnum())
        if not q:
            return [r[0] for r in
                    self.db.execute("SELECT path FROM meta WHERE nfunc > 0")]
        try:
            return [r[0] for r in self.db.execute(
                "SELECT path FROM ftext WHERE ftext MATCH ?", (q,))]
        except Exception:
            return [r[0] for r in
                    self.db.execute("SELECT path FROM meta WHERE nfunc > 0")]

    def doc_freq(self, token: str) -> int:
        """How many indexed files contain this token (prefix match).

        Reads the memoised posting list rather than issuing a second MATCH.
        `count(*)` over an FTS5 MATCH is not a cheap lookup -- FTS5 has no
        stored document frequency, so it walks the whole posting list exactly
        like a normal query does. Doing that here and then again in
        `candidates_ranked` was paying for the same traversal twice.
        """
        return len(self._posting(token))

    def select_anchors(self, anchors: List[str], max_df: float = 0.15,
                       keep_min: int = 2, verbose: bool = True) -> List[str]:
        """Keep only anchors rare enough to actually narrow anything.

        An OR-gate is only as selective as its LEAST selective term: one word
        present in every file matches every file, and the rest of the anchors
        stop mattering. That is exactly what happened on the first ha_core run
        -- anchors were derived from the HyDE text, which is written to look
        like CODE, so it contributed `self`, `call`, `function`, `attr`,
        `async`, `returning`. Those appear in essentially every Python file, so
        the gate dropped 14.3% and the expensive stages ran on the whole repo.

        Document frequency is the fix, and it is measured, not guessed: ask the
        index how common each term is and drop the ubiquitous ones. If that
        would leave too few, keep the rarest `keep_min` regardless, so the gate
        degrades to "less selective" rather than "matches nothing".
        """
        total = max(1, self.stats()[1])
        scored = [(self.doc_freq(t), t) for t in anchors]
        scored = [(df, t) for df, t in scored if df > 0]
        scored.sort()
        kept = [t for df, t in scored if df <= max_df * total]
        dropped = [(t, df) for df, t in scored if df > max_df * total]
        if not kept and scored:
            kept = [t for _, t in scored[:keep_min]]
            dropped = [(t, df) for df, t in scored[keep_min:]]
        if verbose and dropped:
            shown = ", ".join(f"{t} ({100 * df / total:.0f}%)"
                              for t, df in dropped[:8])
            print(f"      too common to narrow anything, dropped: {shown}"
                  f"{' …' if len(dropped) > 8 else ''}")
        return kept

    def stats(self) -> Tuple[int, int]:
        """(files indexed, files with at least one function).

        A full scan of `meta`. It was being run once per `select_anchors` and
        again per `candidates_ranked`, on a table that only `sync` writes -- so
        it is computed once per gate instance and dropped when sync runs.
        """
        if self._stats is None:
            rows = list(self.db.execute(
                "SELECT COUNT(*), COALESCE(SUM(nfunc > 0), 0) FROM meta"))
            self._stats = (rows[0][0], rows[0][1]) if rows else (0, 0)
        return self._stats


# --------------------------------------------------------------------------- #
# FUNCTION GATE — eliminate, do not rank.
#
# The file gate cuts 18,468 files to 400, but a media_player.py holds ~60
# functions and maybe 3 concern shuffle. So 14,208 functions were embedded when
# ~1,500 could possibly match: 95% of the cold-start cost bought nothing.
#
# This filter drops a function only when it shares NO vocabulary with the
# symptom, even after synonym expansion -- "not even 1% related". It is not a
# ranker and must never be used as one. That distinction is the difference
# between a gate and the A1 bug in Aeve's own review, where the vector rank
# could only re-order the lexical top-80 and therefore could never surface the
# lexically-disjoint function it existed to find. Three rules keep it a gate:
#
#   * the survivor cap is in the THOUSANDS, not the top-N
#   * the query vocabulary is widened (thesaurus/WordNet) before matching
#   * matching nothing falls back to the unfiltered set, never to zero
#
# Pure SQLite, no model, prebuilt and incremental -- so it costs nothing in the
# cold path, which is the whole point.
# --------------------------------------------------------------------------- #
FUNC_KEEP = 1500


def keywords_of(unit: "Unit", top: int = 14) -> List[str]:
    """The words that say what this function is ABOUT.

    Identifiers and docstring words, minus stopwords and the rendering's own
    scaffolding ("function", "call", "return"), which appear in every unit and
    therefore separate nothing.
    """
    text = f"{unit.context} {unit.english}"
    out, seen = [], set()
    for w in _WORD_RE.findall(text):
        for piece in split_identifier(w).split():
            if len(piece) < 3 or piece in _STOP or piece in _SCAFFOLD:
                continue
            if piece not in seen:
                seen.add(piece)
                out.append(piece)
    return out[:top]


#: Words the English rendering itself emits for every function. Indexing them
#: would make every function match every query -- the same mistake that made the
#: file gate keep 86% of ha_core when anchors came from the code-shaped query.
_SCAFFOLD = {
    "function", "taking", "call", "return", "returns", "self", "async",
    "await", "value", "text", "purpose", "class", "arguments", "argument",
    "nothing", "index", "item", "items", "data", "result", "true", "false",
    "none", "set", "get", "the", "with", "dot", "and", "otherwise", "then",
}


class FunctionGate:
    """FTS5 index of per-function keywords. Same shape as FileGate, one level
    down: keyed by (file, qname, line) so a hit maps straight back to a Unit."""

    #: 2: the Rust extractor stopped stopwording the declaration name, so every
    #: keyword row written before it is wrong in the one way that matters.
    #: 3: the extractor now indexes the FILE PATH as well. Every row written by
    #: schema 2 lacks it, and a stale row is indistinguishable from a function
    #: whose path genuinely does not match -- the failure is silent and looks
    #: exactly like the bug this fixed. 122,000 rows must be rebuilt.
    #: Bump this whenever the EXTRACTOR changes, not just the table shape --
    #: the index is a cache of that function's output.
    SCHEMA = 3

    def __init__(self, db_path: str):
        import sqlite3
        self.db = sqlite3.connect(db_path)
        for pragma in ("journal_mode=WAL", "synchronous=OFF",
                       "temp_store=MEMORY", "cache_size=-65536"):
            self.db.execute(f"PRAGMA {pragma}")
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(fmeta)")}
        ver = list(self.db.execute("PRAGMA user_version"))[0][0]
        if cols and (ver != self.SCHEMA or "uid" not in cols):
            # `fstate` MUST go too. It holds `indexed_at`, and `index_repo`
            # passes that to the extractor as --newer-than. Dropping the data
            # but keeping the watermark means the rebuild re-reads only the
            # handful of files touched since the last run and calls the result
            # a full index -- an empty gate that reports success.
            self.db.executescript("DROP TABLE IF EXISTS fmeta;"
                                  "DROP TABLE IF EXISTS fkw;"
                                  "DROP TABLE IF EXISTS fstate;")
        self.db.execute("CREATE TABLE IF NOT EXISTS fmeta("
                        "uid TEXT PRIMARY KEY, file TEXT, qname TEXT, "
                        "line INTEGER, rowid_fts INTEGER)")
        self.db.execute("CREATE INDEX IF NOT EXISTS fmeta_fts "
                        "ON fmeta(rowid_fts)")
        self.db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS fkw USING fts5("
                        "kw, tokenize='unicode61')")
        self.db.execute("CREATE INDEX IF NOT EXISTS fmeta_file ON fmeta(file)")
        self.db.execute(f"PRAGMA user_version={self.SCHEMA}")
        self.db.commit()

    @staticmethod
    def _uid(u: "Unit") -> str:
        # Bare name, matching what the Rust extractor emits -- it is parser-free
        # and does not know class nesting. One scheme for both writers, or the
        # gap-fill below cannot tell what is already indexed.
        return f"{u.file.replace(chr(92), '/')}::{u.qname.rsplit('.', 1)[-1]}"

    @staticmethod
    def _rust_binary() -> Optional[str]:
        here = os.path.dirname(os.path.abspath(__file__))
        for cand in (os.path.join(here, "c2e_extract", "target", "release",
                                  "c2e_extract.exe"),
                     os.path.join(here, "c2e_extract", "target", "release",
                                  "c2e_extract"),
                     os.path.join(here, "c2e_extract.exe"),
                     os.path.join(here, "c2e_extract")):
            if os.path.isfile(cand):
                return cand
        return None

    def index_repo(self, root: str, exts: str = "py",
                   verbose: bool = True) -> int:
        """Index EVERY function in the repo using the Rust extractor.

        This is the point of the Rust binary. The Python path can only afford to
        index the files a file-gate already chose, so a function the file gate
        missed can never be rescued -- the filter is blind exactly where it most
        needs to see. At ~24x (measured: 2,000 files in 0.99s vs 23.6s, and that
        was on two threads) indexing the whole repository up front becomes the
        cheap option, and the gate stops depending on a guess made before it.

        Returns rows indexed, or -1 when the binary is absent -- callers fall
        back to per-unit indexing rather than silently gating on nothing.
        """
        import json as _json
        import subprocess
        import time

        exe = self._rust_binary()
        if not exe:
            return -1
        t0 = time.time()

        # INCREMENTAL. The first version re-scanned the whole repo on every
        # call -- 45s on ha_core, paid again on every query, which is not an
        # index, it is a recomputation with a database attached. Store when the
        # last scan started and hand that to the extractor, so a second run
        # reads only what changed.
        self.db.execute("CREATE TABLE IF NOT EXISTS fstate(k TEXT PRIMARY KEY, "
                        "v INTEGER)")
        row = list(self.db.execute("SELECT v FROM fstate WHERE k='indexed_at'"))
        last = row[0][0] if row else 0
        started = int(time.time())

        cmd = [exe, root, "--ext", exts]
        if last:
            cmd += ["--newer-than", str(last)]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace",
                                  timeout=900)
        except Exception as exc:
            _logger.warning("c2e_extract failed (%s); using the Python path", exc)
            return -1
        if proc.returncode != 0 or proc.stdout is None:
            _logger.warning("c2e_extract exit %s: %s", proc.returncode,
                            (proc.stderr or "")[:200])
            return -1

        cur = self.db.cursor()
        rows, n = [], 0
        touched = set()
        parsed = []
        for line in proc.stdout.splitlines():
            try:
                d = _json.loads(line)
            except ValueError:
                continue
            parsed.append(d)
            touched.add(d["file"])
        # Replace only the files this pass re-read. A full DELETE would throw
        # away every unchanged file's keywords and make "incremental" a lie.
        # Left as a per-file loop ON PURPOSE. Rewriting it set-based (temp table
        # + `DELETE ... WHERE rowid IN (SELECT ...)`) looks like the obvious
        # improvement and MEASURED 1.5x SLOWER on 120k rows / 4,000 changed
        # files: `fmeta_file` already makes each lookup O(log n), and the
        # subquery form costs SQLite the rowid-ordered delete plan it gets here.
        for f in touched:
            for (rid,) in cur.execute(
                    "SELECT rowid_fts FROM fmeta WHERE file = ?", (f,)):
                cur.execute("DELETE FROM fkw WHERE rowid = ?", (rid,))
            cur.execute("DELETE FROM fmeta WHERE file = ?", (f,))
        # Also left alone. Pre-assigning rowids so both tables could be written
        # with `executemany` measured 1.1x SLOWER on 120k rows -- the FTS5
        # tokenizer dominates, `lastrowid` is free, and batching the whole run
        # into one list costs memory proportional to the repo. The 5,000-row
        # flush below is what keeps this bounded.
        for d in parsed:
            cur.execute("INSERT INTO fkw(kw) VALUES(?)", (" ".join(d["kw"]),))
            rows.append((f"{d['file']}::{d['name']}", d["file"], d["name"],
                         d["line"], cur.lastrowid))
            n += 1
            if len(rows) >= 5000:
                cur.executemany("INSERT OR REPLACE INTO fmeta VALUES(?,?,?,?,?)",
                                rows)
                rows.clear()
        if rows:
            cur.executemany("INSERT OR REPLACE INTO fmeta VALUES(?,?,?,?,?)", rows)
        cur.execute("INSERT OR REPLACE INTO fstate VALUES('indexed_at', ?)",
                    (started,))
        self.db.commit()
        total = list(self.db.execute("SELECT count(*) FROM fmeta"))[0][0]
        if verbose:
            how = (f"{n} function(s) in {len(touched)} changed file(s)"
                   if last else f"{n} function(s) from the whole repo")
            print(f"      c2e_extract: {how} in {time.time() - t0:.1f}s "
                  f"({total} indexed total)", flush=True)
        return n

    @staticmethod
    def _fts_query(terms: List[str]) -> Optional[str]:
        terms = [t for t in {t.lower() for t in terms}
                 if t.isalnum() and len(t) > 2]
        return " OR ".join(f'"{t}"*' for t in terms) if terms else None

    def matching_names(self, terms: List[str]) -> Dict[tuple, float]:
        """{(file, bare_name): rank} for functions whose keywords hit a term.

        RANKED, and that is not a nicety. The survivor cap has to cut somewhere,
        and until now it cut by list position -- 25,851 matches truncated to the
        first 1,500 in corpus order, which is a coin flip weighted by filename.
        Every one of the 20 planted bugs was discarded that way while its
        function sat in the match set. A filter that drops the answer for a
        reason unrelated to the query is worse than no filter, because it looks
        like it worked.

        `bm25` is FTS5's built-in relevance, computed during the scan that was
        happening anyway: a function matching three rare terms now outranks one
        matching `async` alone. Lower is better, so it is negated here.
        """
        q = self._fts_query(terms)
        if not q:
            return {}
        try:
            return {(r[0], r[1]): -r[2] for r in self.db.execute(
                "SELECT m.file, m.qname, bm25(fkw) FROM fkw f "
                "JOIN fmeta m ON m.rowid_fts = f.rowid WHERE f.fkw MATCH ?",
                (q,))}
        except Exception as exc:
            _logger.warning("function gate query failed (%s)", exc)
            return {}

    def explain(self, unit: "Unit", terms: List[str]) -> dict:
        """Everything this gate knows about ONE unit, for diagnosing a miss.

        Written after two rounds of guessing which stage lost the answer. A
        filter that says only "dropped" forces you to re-run a 25-minute eval to
        test each hypothesis; one that reports the unit's indexed keywords, the
        terms it actually hit and its rank among the match set answers it in a
        single case.
        """
        uid = self._uid(unit)
        row = list(self.db.execute(
            "SELECT rowid_fts FROM fmeta WHERE uid = ?", (uid,)))
        if not row:
            return {"indexed": False, "uid": uid}
        rid = row[0][0]
        kw = list(self.db.execute("SELECT kw FROM fkw WHERE rowid = ?", (rid,)))
        kws = (kw[0][0].split() if kw else [])
        want = [t for t in {t.lower() for t in terms}
                if t.isalnum() and len(t) > 2]
        hit = sorted(set(kws) & set(want))
        info = {"indexed": True, "uid": uid, "keywords": kws,
                "terms": sorted(want), "hit": hit, "rank": None, "matched": 0}
        q = self._fts_query(terms)
        if not q:
            return info
        try:
            rows = list(self.db.execute(
                "SELECT m.uid FROM fkw f JOIN fmeta m ON m.rowid_fts = f.rowid "
                "WHERE f.fkw MATCH ? ORDER BY bm25(fkw)", (q,)))
        except Exception:
            return info
        info["matched"] = len(rows)
        for i, (u,) in enumerate(rows, 1):
            if u == uid:
                info["rank"] = i
                break
        return info

    def survivors_by_name(self, units: List["Unit"], terms: List[str],
                          cap: int = FUNC_KEEP, verbose: bool = True,
                          admit_files: Optional[List[str]] = None,
                          admit_top: int = 50,
                          admit_forced: Optional[set] = None):
        """Keep units whose (file, bare name) matched the repo-wide index,
        PLUS every unit from the `admit_top` best files the previous stage
        ranked, whether or not they matched anything.

        Matched on the BARE name because the Rust extractor is parser-free and
        does not know class nesting -- it reports `shuffle`, Python reports
        `Volumio.shuffle`. Matching the bare name inside the same file is exact
        enough for a filter and avoids pretending the heuristic knows more than
        it does.

        THE ADMIT FLOOR, and why a keyword filter must never be the last word.

        This gate used to be a hard filter: no shared term, no survival. That
        makes a cheap stage the ceiling of the whole system, because it deletes
        -- irreversibly -- what the ranker behind it has embeddings, structure,
        a path prior and fusion to judge. Five of seven failures in the last
        realistic-phrasing run died here, every one of them explaining itself
        identically:

            terms it hit : (none -- cannot match)
            bm25 rank    : None of 18423 matched (cap 1500)

        Not rank 1501. Not in the result set at all. Raising the cap cannot
        reach a function the query never matched, which is why RUN C
        (--func-keep 6000) recovered nothing and lost three points of recall@1
        buying candidates it could not rank.

        So the gate now ORDERS rather than DELETES, in the region where the
        previous stage was confident. The file gate already ranked these files
        by anchor rarity; the top of that list is the best evidence anything in
        the pipeline has about where to look, and discarding its contents for
        want of a token is throwing away the better signal to obey the worse
        one. Below `admit_top` the keyword filter still applies, so the cost is
        bounded by how many functions live in those files -- on ha_core the top
        50 files hold ~600, against a 1500 cap.

        `admit_top=0` restores the old hard-filter behaviour exactly, so the
        floor is an ablation and not an assumption.
        """
        import time
        _t = time.time()
        hits = self.matching_names(terms)
        if verbose:
            print(f"      keyword index: {len(hits)} function(s) matched "
                  f"{len(terms)} term(s) in {time.time() - _t:.1f}s", flush=True)
        if not hits:
            if verbose:
                print("      function gate matched nothing — keeping all")
            return units
        names: Dict[str, Dict[str, float]] = {}
        for (f, n), sc in hits.items():
            names.setdefault(f.replace("\\", "/").lower(), {})[n] = sc
        # The floor set, and the score admitted units carry.
        #
        # They are given the WORST matched score rather than the best, so they
        # sit behind everything the keyword index actually matched and are the
        # first thing evicted if the cap binds. The floor is insurance against
        # a total loss, not a claim that an unmatched function is a good
        # candidate -- promoting them would be the mirror of the bug it fixes.
        floor: set = set()
        if admit_top and admit_files:
            floor = {f.replace("\\", "/").lower()
                     for f in admit_files[:admit_top]}
        # FILES ADMITTED FOR A REASON MUST SURVIVE THIS STAGE TOO.
        #
        # Third time this exact architectural error has bitten. `prior_boost`
        # re-weighted files the FILE gate had already deleted, so `pin_files`
        # was added to admit them. `_graph_expand` then admitted files no
        # anchor could name. And then the FUNCTION gate threw the units away
        # again, because a file admitted by structure or by a plan matches the
        # symptom's words no better than it ever did -- that is WHY it needed
        # admitting.
        #
        # Measured, `--max-files 2000`:
        #
        #   EXPLAIN homeassistant/helpers/http.py::json
        #     terms it hit  : helpers
        #     bm25 rank     : 11362 of 11362 matched (cap 1500)
        #
        # Dead last of eleven thousand. No cap reaches that, and the general
        # admit floor cannot either: it covers the top `admit_top` files by
        # FILE-GATE rank, and this file has no anchor to rank on -- `helpers`
        # was dropped by select_anchors as too common. The evidence that it
        # belongs is not lexical at all; it came from the graph.
        #
        # So forced units bypass BOTH the keyword filter and the cap. They are
        # bounded by how many files the admitting stage is allowed to force,
        # not by anything here.
        forced: set = {f.replace("\\", "/").lower()
                       for f in (admit_forced or ())}
        keep, admitted, kept_forced = [], 0, []
        worst = min(hits.values()) if hits else 0.0
        for u in units:
            fk = u.file.replace("\\", "/").lower()
            bare = u.qname.rsplit(".", 1)[-1]
            sc = names.get(fk, {}).get(bare)
            if fk in forced:
                kept_forced.append(u)
            elif sc is not None:
                keep.append((sc, u))
            elif fk in floor:
                keep.append((worst - 1.0, u))
                admitted += 1
        if not keep:
            if verbose:
                print("      function gate matched nothing in these units — "
                      "keeping all")
            return units
        n_match = len(keep)
        if cap and n_match > cap:
            import heapq
            keep = heapq.nlargest(cap, keep, key=lambda t: t[0])
        # Forced units are ADDITIVE to the cap, for the same reason the file
        # gate's reservation is: taking them from the budget would evict
        # exactly the units the mechanism exists to protect, since they are
        # low-scoring by construction -- that is the whole reason they needed
        # forcing.
        out = [u for _, u in keep] + kept_forced
        if verbose:
            note = (f"; CAP BOUND — {n_match} matched, kept the {cap} best by "
                    f"bm25, so the answer can be at {cap}+1. Raise --func-keep "
                    f"or tighten the symptom terms."
                    if cap and n_match > cap else "")
            adm = (f"; admit floor kept {admitted} unmatched function(s) from "
                   f"the top {admit_top} gated file(s)" if admitted else "")
            adm += (f"; {len(kept_forced)} function(s) FORCED from "
                    f"{len(forced)} file(s) admitted by plan/graph"
                    if kept_forced else "")
            print(f"      function gate: {len(units)} -> {len(out)} function(s) "
                  f"({100 * (1 - len(out) / max(1, len(units))):.1f}% dropped)"
                  f"{adm}{note}")
        return out

    def index_missing(self, units: List["Unit"], verbose: bool = True) -> int:
        """Index only the units the Rust extractor did not produce.

        Rust is parser-free, so it misses what its declaration heuristic cannot
        see -- decorated one-liners, unusual layouts, and anything in a file it
        skipped. Re-running the Python extractor over everything would redo
        ~122,000 functions to add a few hundred; this indexes exactly the
        difference, so the two are complementary instead of redundant.
        """
        missing = self._not_indexed(units)
        if not missing:
            if verbose:
                print("      keyword index: complete, no gaps to fill",
                      flush=True)
            return 0
        n = self.index(missing, verbose=False)
        if verbose:
            print(f"      keyword index: filled {n} gap(s) the Rust extractor "
                  f"missed ({100 * n / max(1, len(units)):.1f}% of this slice)",
                  flush=True)
        return n

    def _not_indexed(self, units: List["Unit"]) -> List["Unit"]:
        """The units with no row in `fmeta` yet.

        `SELECT uid FROM fmeta` pulled all 114,299 uids into a Python set to
        answer a question about a few thousand of them -- O(N) work and O(N)
        memory to serve O(u) lookups. A temp table plus an anti-join against the
        `uid` PRIMARY KEY is O(u log N) and touches nothing else.
        """
        if not units:
            return []
        by_uid = {}
        for u in units:                       # last writer wins, as before
            by_uid[self._uid(u)] = u
        self.db.execute("CREATE TEMP TABLE IF NOT EXISTS ask(uid TEXT PRIMARY KEY)")
        self.db.execute("DELETE FROM ask")
        self.db.executemany("INSERT OR IGNORE INTO ask VALUES(?)",
                            [(k,) for k in by_uid])
        gaps = [r[0] for r in self.db.execute(
            "SELECT a.uid FROM ask a LEFT JOIN fmeta m ON m.uid = a.uid "
            "WHERE m.uid IS NULL")]
        return [by_uid[g] for g in gaps]

    def index(self, units: List["Unit"], verbose: bool = True) -> int:
        import time
        cur = self.db.cursor()
        units = self._not_indexed(units)
        rows, t0 = [], time.time()
        added = 0
        for i, u in enumerate(units, 1):
            uid = self._uid(u)
            cur.execute("INSERT INTO fkw(kw) VALUES(?)",
                        (" ".join(keywords_of(u)),))
            rows.append((uid, u.file, u.qname, u.line, cur.lastrowid))
            added += 1
            if len(rows) >= 2000:
                cur.executemany("INSERT OR REPLACE INTO fmeta VALUES(?,?,?,?,?)",
                                rows)
                rows.clear()
            if verbose and len(units) > 2000 and i % max(1, len(units) // 50) == 0:
                progress(i, len(units), "functions indexed", t0)
        if rows:
            cur.executemany("INSERT OR REPLACE INTO fmeta VALUES(?,?,?,?,?)", rows)
        self.db.commit()
        return added

    def survivors(self, units: List["Unit"], terms: List[str],
                  cap: int = FUNC_KEEP, verbose: bool = True) -> List["Unit"]:
        """Units sharing at least one term. Never returns fewer than it must."""
        q = self._fts_query(terms)
        if not q:
            return units
        try:
            hits = {r[0]: -r[1] for r in self.db.execute(
                "SELECT m.uid, bm25(fkw) FROM fkw f "
                "JOIN fmeta m ON m.rowid_fts = f.rowid WHERE f.fkw MATCH ?",
                (q,))}
        except Exception as exc:
            _logger.warning("function gate query failed (%s); keeping all", exc)
            return units
        keep = [(hits[self._uid(u)], u) for u in units if self._uid(u) in hits]
        if not keep:
            if verbose:
                print("      function gate matched nothing — keeping all "
                      "(a gate that returns zero is a bug, not a filter)")
            return units
        n_match = len(keep)
        if cap and n_match > cap:
            # Ranked cut, never a slice. See `matching_names`.
            import heapq
            keep = heapq.nlargest(cap, keep, key=lambda t: t[0])
        out = [u for _, u in keep]
        if verbose:
            note = (f"; CAP BOUND — {n_match} matched, kept the {cap} best by bm25"
                    if cap and n_match > cap else "")
            print(f"      function gate: {len(units)} -> {len(out)} function(s) "
                  f"({100 * (1 - len(out) / max(1, len(units))):.1f}% dropped)"
                  f"{note}")
        return out


#: Hard ceiling on expanded terms. An OR of 100 prefix-matched terms is both
#: slow in FTS5 and useless as a filter -- widen far enough and everything
#: matches, which is the file gate's 86% failure in a new costume.
MAX_TERMS = 40


def expand_terms(text: str, extra: Optional[List[str]] = None,
                 verbose: bool = False) -> List[str]:
    """Symptom words plus synonyms. Widening is what keeps this a gate rather
    than a ranker: a function that shares MEANING but no vocabulary has to
    survive to reach the embedder.

    Time-boxed. `thinking.synonyms` loads the nltk WordNet corpus on first use,
    which can block for a long time (or try to download) on a machine where it
    has never been loaded -- and a gate that hangs before it filters anything is
    worse than a gate that only has the thesaurus.
    """
    import time
    base = set(anchors_from(text, extra))
    seed = sorted(base)
    t0 = time.time()
    added = 0
    for mod, fn in (("thinking.synonyms", "expand"),
                    ("thinking.thesaurus", "expand")):
        try:
            _m = __import__(mod, fromlist=[fn])
            _ex = getattr(_m, fn)
        except Exception:
            continue
        for w in seed:
            if time.time() - t0 > 5.0:
                if verbose:
                    print(f"      synonym expansion timed out after 5s; "
                          f"using {len(base)} term(s)", flush=True)
                break
            try:
                for syn in (_ex(w) or []):
                    for piece in split_identifier(str(syn)).split():
                        if len(piece) > 2 and piece not in base:
                            base.add(piece)
                            added += 1
            except Exception:
                continue
        break                      # first module that imports wins
    out = sorted(base)
    if len(out) > MAX_TERMS:
        # Keep the original symptom words; drop the tail of the expansion.
        keep = [t for t in seed][:MAX_TERMS]
        extra_terms = [t for t in out if t not in seed]
        out = sorted(set(keep + extra_terms[:max(0, MAX_TERMS - len(keep))]))
    if verbose:
        print(f"      terms: {len(seed)} from the symptom + {added} synonym(s) "
              f"-> {len(out)} used ({time.time() - t0:.1f}s)", flush=True)
    return out


# --------------------------------------------------------------------------- #
# Chunking — the thing that decides whether this works at all.
#
# MiniLM's context is 256 word-pieces and it truncates SILENTLY past that. The
# English rendering is longer than the source it came from, so a 40+ line
# function loses its tail -- and a bug is as likely to be in the tail as in the
# head. Embedding one vector per function would therefore make long functions
# systematically unfindable, with no error to tell you it happened.
#
# So a unit is embedded as overlapping WINDOWS, and its score is the best
# window. Overlap keeps a construct that straddles a boundary intact. This also
# sharpens matching: a symptom usually corresponds to a few lines, and a single
# vector averaged over 200 lines washes those lines out.
# --------------------------------------------------------------------------- #
CHUNK_LINES = 20
CHUNK_OVERLAP = 5

#: Token window for the summary pass. A ~40-word summary fits in 64 tokens, and
#: transformer cost grows faster than linearly in sequence length -- so running
#: stage 1 at the full 192 would pay ~3x for padding nothing uses.
STAGE1_SEQ = 64


#: Structural markers worth keeping in a summary: these are the tokens that
#: distinguish a function from its own inverted twin, and they are exactly what
#: a bag-of-keywords summary would otherwise drop.
_MARKERS = ("IS-NONE", "IS-NOT-NONE", "EQUALS", "NOT-EQUALS", "BREAK",
            "CONTINUE", "RAISE", "CATCHING", "TRUE", "FALSE", "NONE",
            "LESS-THAN", "GREATER-THAN", "LESS-OR-EQUAL", "GREATER-OR-EQUAL",
            "TRUE-DIVIDED-BY", "FLOOR-DIVIDED-BY", "ASSERT", "NOT")


def summary_of(unit: "Unit", max_words: int = 40) -> str:
    """A short routing text for one function: ~40 words instead of ~600.

    THIS IS THE COST FIX. Embedding full bodies meant 2.3 windows per function
    at ~190 tokens each; a first query on ha_core spent ~7 minutes before the
    user saw anything, which is not a tuning problem, it is a design one.

    Measured, honestly: a summary is ~4.7x less TEXT and one vector per function
    instead of 2.3, but sequence COUNT costs as much as sequence length, so the
    cascade is worth about 3.4x on its own -- not the 20x the text ratio
    suggests. Stage 1 is run at a shorter token window (see STAGE1_SEQ) because
    a 40-word summary does not need a 192-token one, and that is where the rest
    of the saving comes from.

    Keeps: the repo/class context, the signature, the docstring's first words,
    the distinctive identifiers, and the structural markers. Dropping the
    markers would make a summary identical to its own inverted twin.
    """
    lines = unit.english.split("\n")
    head = lines[0]
    doc = ""
    body = lines[1:]
    if body and body[0].strip().startswith("its purpose:"):
        doc = body[0].strip()[len("its purpose:"):].strip()
        body = body[1:]
    text = " ".join(body)
    marks = [m for m in _MARKERS if m in text]
    seen, ident = set(), []
    for w in _WORD_RE.findall(text):
        lw = w.lower()
        if lw in seen or lw in _STOP or len(lw) < 3:
            continue
        seen.add(lw)
        ident.append(lw)
    parts = [f"{unit.context}: " if unit.context else "", head,
             " ".join(doc.split()[:12]),
             " ".join(ident[:max_words]), " ".join(marks[:8])]
    return " ".join(p for p in parts if p).strip()


def chunks_of(unit: "Unit", size: int = CHUNK_LINES,
              overlap: int = CHUNK_OVERLAP) -> List[Tuple[str, int]]:
    """[(text, line_offset_within_unit)] — the header rides along on every
    window so each one keeps the function's name and purpose as context."""
    lines = unit.english.split("\n")
    head = f"{unit.context}: {lines[0]}" if unit.context else lines[0]
    body = lines[1:]
    if not body:
        return [(head, 0)]
    step = max(1, size - overlap)
    out = []
    for i in range(0, len(body), step):
        window = body[i:i + size]
        if not window:
            break
        out.append((head + "\n" + "\n".join(window), i + 1))
        if i + size >= len(body):
            break
    return out


def detect_device(verbose: bool = True) -> str:
    """"cuda" only when a usable GPU is actually present, else "cpu".

    Checked, never assumed. `torch.cuda.is_available()` is False on a CPU-only
    wheel even with a card in the machine, and forcing "cuda" then raises at the
    first encode -- after the model has loaded and the user has waited.
    """
    try:
        import torch
        if torch.cuda.is_available() and torch.cuda.device_count() > 0:
            n = torch.cuda.get_device_name(0)
            gb = torch.cuda.get_device_properties(0).total_memory / 1e9
            if verbose:
                print(f"  device: cuda — {n} ({gb:.1f} GB)")
            return "cuda"
        if verbose:
            cuda_build = getattr(torch.version, "cuda", None)
            print(f"  device: cpu (torch {torch.__version__}"
                  + (f", cuda build {cuda_build}" if cuda_build else ", cpu-only build")
                  + ")")
    except Exception:
        pass
    return "cpu"


def load_static_embedder(model_name: str, verbose: bool = True):
    """model2vec: a sentence-transformer distilled into a LOOKUP TABLE.

    No forward pass at all -- token vectors that already encode what the
    transformer learned, pooled. Roughly 500x faster on CPU for ~85-95% of the
    retrieval quality, which makes it the right STAGE 1: it ranks every function
    on the FULL English text in about a second, and the real model then re-ranks
    the survivors on that same text.

    That is the distinction from the summary router I shipped and you rejected:
    there, stage 1 saw less TEXT. Here it sees the same text through a smaller
    model. Nothing is thrown away before the strong model gets a chance.

    What it genuinely loses: context and word order, like any static embedding.
    So it routes; it never decides.
    """
    from model2vec import StaticModel
    model = StaticModel.from_pretrained(model_name)

    def embed(texts):
        return model.encode(list(texts))

    embed.model_name = f"model2vec:{model_name}"
    embed.max_seq_length = None
    embed.query_prefix = ""
    embed.set_max_seq = lambda n: None
    embed.is_static = True
    if verbose:
        print(f"  stage-1 model: {model_name} (static, no forward pass)")
    return embed


def load_embedder(model_name: str = "all-MiniLM-L6-v2", batch_size: int = 256,
                  max_seq: Optional[int] = 192, threads: Optional[int] = None,
                  device: Optional[str] = None, verbose: bool = True):
    """A callable(list[str]) -> ndarray.

    Backends, chosen by the model name:
      model2vec/<id>  static lookup table, no forward pass  (~500x)
      onnx/<dir>      ONNX Runtime, INT8-quantizable        (2-4x)
      <hf id>         sentence-transformers, cuda when present

    The knobs that matter more than the model: device, batch size, and sequence
    length. Cost grows faster than linearly in tokens, and torch on Windows
    frequently comes up single-threaded.
    """
    import os as _os

    if str(model_name).startswith("model2vec/"):
        return load_static_embedder(model_name[len("model2vec/"):], verbose)

    if str(model_name).startswith("onnx/"):
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from memory.onnx_embedder import OnnxEmbedder
        m = OnnxEmbedder(model_name[len("onnx/"):])

        def embed_onnx(texts):
            return m.encode(list(texts), batch_size=batch_size,
                            normalize_embeddings=True)
        embed_onnx.model_name = model_name
        embed_onnx.max_seq_length = max_seq
        embed_onnx.query_prefix = ""
        embed_onnx.set_max_seq = lambda n: None
        if verbose:
            print(f"  backend: ONNX Runtime INT8 ({model_name[len('onnx/'):]})")
        return embed_onnx

    dev = device or detect_device(verbose)
    try:
        import torch
        if dev == "cpu":
            n = threads or _os.cpu_count() or 4
            torch.set_num_threads(max(1, n))
            if verbose:
                print(f"  torch {torch.__version__}, "
                      f"{torch.get_num_threads()} thread(s)")
    except Exception as e:
        if verbose:
            print(f"  backend: torch unavailable for tuning ({e})")

    from sentence_transformers import SentenceTransformer
    model = SentenceTransformer(model_name, device=dev)
    if max_seq:
        model.max_seq_length = min(max_seq, model.max_seq_length or max_seq)
    # A GPU is not helped by the CPU batch size; feed it far more per call.
    bs = batch_size * 4 if dev == "cuda" else batch_size

    def embed(texts):
        return model.encode(list(texts), batch_size=bs,
                            normalize_embeddings=True,
                            show_progress_bar=False, convert_to_numpy=True)

    def set_max_seq(n):
        model.max_seq_length = n or (max_seq or 192)
        embed.max_seq_length = model.max_seq_length

    embed.set_max_seq = set_max_seq
    embed.model_name = model_name
    embed.max_seq_length = getattr(model, "max_seq_length", None)
    embed.device = dev
    low = model_name.lower()
    embed.query_prefix = (
        "Represent this sentence for searching relevant passages: "
        if "bge" in low else "query: " if "e5" in low else "")
    return embed


class ChunkCache:
    """Per-chunk vector cache, keyed by (model, chunk text).

    The whole-corpus cache this replaces was keyed by a hash of the ENTIRE text
    list, so it only ever hit when the exact same file set came back. But the
    gate selects a different file set for every symptom -- so in practice it
    missed every single time, and each query re-embedded thousands of chunks it
    had already seen. Keying per chunk means overlapping queries reuse
    everything they share, and a second symptom over the same neighbourhood is
    nearly free.
    """

    def __init__(self, path: str, model_name: str):
        import sqlite3
        self.model = model_name
        self.db = sqlite3.connect(path)
        for pragma in ("journal_mode=WAL", "synchronous=OFF",
                       "temp_store=MEMORY", "cache_size=-65536"):
            self.db.execute(f"PRAGMA {pragma}")
        self.db.execute("CREATE TABLE IF NOT EXISTS vec("
                        "k TEXT PRIMARY KEY, v BLOB)")
        self.db.commit()

    @staticmethod
    def _key(model: str, text: str, seq: Optional[int] = None) -> str:
        import hashlib
        # The window is part of the key. The same text embedded at 64 tokens and
        # at 192 gives different vectors, and silently reusing one for the other
        # mixes two embedding spaces -- the failure mode that looks valid
        # forever and is invisible by eye.
        return hashlib.sha1(
            f"{model}\x00{seq or 0}\x00{text}".encode("utf-8",
                                                       "replace")).hexdigest()

    def get_many(self, texts: List[str], seq: Optional[int] = None,
                 keys: Optional[List[str]] = None):
        """Vectors already stored for these texts.

        `seq` is NOT optional in effect -- it is part of the key. Omitting it
        here while `embed_texts` included it meant every write went in under one
        key and every read asked for another, so the cache was a pure write-only
        log: it grew, it never hit, and every query re-embedded from scratch.
        Callers that already computed the keys pass them in rather than paying a
        second sha1 over every chunk.
        """
        import numpy as np
        if keys is None:
            keys = [self._key(self.model, t, seq) for t in texts]
        found = {}
        # One temp table + an index-backed join, instead of chunked `IN (...)`
        # lists. `vec.k` is the PRIMARY KEY, so this is O(n log N) lookups with
        # no 900-variable ceiling and no per-chunk Python round trip.
        self.db.execute("CREATE TEMP TABLE IF NOT EXISTS want(k TEXT PRIMARY KEY)")
        self.db.execute("DELETE FROM want")
        self.db.executemany("INSERT OR IGNORE INTO want VALUES(?)",
                            [(k,) for k in keys])
        for k, v in self.db.execute(
                "SELECT v.k, v.v FROM want w JOIN vec v ON v.k = w.k"):
            found[k] = np.frombuffer(v, dtype="float32")
        return keys, found

    def put_many(self, keys: List[str], vecs) -> None:
        self.db.executemany(
            "INSERT OR REPLACE INTO vec VALUES(?,?)",
            [(k, v.astype("float32").tobytes()) for k, v in zip(keys, vecs)])
        self.db.commit()


def _cache_path(root: str, model_name: str, mode: str) -> str:
    import hashlib
    key = hashlib.sha256(f"{os.path.abspath(root)}|{model_name}|{mode}"
                         .encode()).hexdigest()[:16]
    return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        f".c2e_{key}.npz")


def embed_texts(texts: List[str], embed_fn, cache: Optional[str] = None,
                verbose: bool = True, label: str = "chunks"):
    """Vectors for arbitrary texts: cached per text, deduped, batched, progress.

    Shared by both stages so the summary pass gets the same cache and the same
    visible progress as the full pass.
    """
    import numpy as np
    import time

    if not texts:
        return np.zeros((0, 1), dtype="float32")

    model_name = getattr(embed_fn, "model_name", "?")
    seq = getattr(embed_fn, "max_seq_length", None)
    keys = [ChunkCache._key(model_name, t, seq) for t in texts]
    found, store = {}, None
    if cache:
        try:
            store = ChunkCache(cache, model_name)
            # Same keys the writer uses, computed once. Passing them in is not
            # an optimisation detail: recomputing them here is exactly how the
            # read and the write drifted apart.
            _, found = store.get_many(texts, seq, keys=keys)
        except Exception:
            found, store = {}, None

    todo, first_of = [], {}
    for i, k in enumerate(keys):
        if k in found or k in first_of:
            continue
        first_of[k] = i
        todo.append(i)

    if verbose:
        print(f"  {len(texts)} {label}; {len(set(keys))} unique, "
              f"{len(set(keys)) - len(todo)} cached, {len(todo)} to embed",
              flush=True)

    dim = len(next(iter(found.values()))) if found else None
    fresh = {}
    if todo:
        t0 = time.time()
        BATCH = 512
        for i in range(0, len(todo), BATCH):
            idxs = todo[i:i + BATCH]
            got = np.asarray(embed_fn([texts[j] for j in idxs]), dtype="float32")
            dim = got.shape[1]
            for j, v in zip(idxs, got):
                fresh[keys[j]] = v
            if verbose:
                progress(min(i + BATCH, len(todo)), len(todo),
                         f"{label} embedded", t0)
        if store is not None:
            try:
                store.put_many([keys[j] for j in todo],
                               [fresh[keys[j]] for j in todo])
            except Exception:
                pass

    vecs = np.empty((len(texts), dim or 1), dtype="float32")
    for i, k in enumerate(keys):
        vecs[i] = fresh[k] if k in fresh else found[k]
    vecs /= (np.linalg.norm(vecs, axis=1, keepdims=True) + 1e-9)
    return vecs


def embed_units(units: List[Unit], embed_fn, cache: Optional[str] = None,
                verbose: bool = True):
    """Full-detail vectors: every sliding window of every unit."""
    texts, owner = [], []
    for idx, u in enumerate(units):
        for text, off in chunks_of(u):
            texts.append(text)
            owner.append((idx, off))
    return embed_texts(texts, embed_fn, cache, verbose, "chunks"), owner


# --------------------------------------------------------------------------- #
# Retrieval
#
# Three rankers over the same English surface, so the comparison is apples to
# apples. `lexical` is the baseline the embedder has to BEAT -- if it does not,
# it is not earning its latency.
# --------------------------------------------------------------------------- #
#: What a bug report says ABOUT the bug, as opposed to about the code. These
#: are the most dangerous words in a symptom, not the least: they are RARE, so
#: IDF trusts them most, and they collide with real identifiers. Measured on
#: shelly -- `wrong` (idf 7.31), `setting` (5.93), `right` (5.70) were the
#: three highest-weighted terms in the query, and `right` was matching
#: `right_slot_intensity`, a physical channel on the device. The user meant
#: "correct". Rare and wrong is worse than common and wrong.
#:
#: These belong to the JUDGE -- "could this code produce that behaviour" -- not
#: to retrieval, which can only match strings.
_JUDGEMENT = {
    "wrong", "right", "correct", "incorrect", "broken", "broke", "breaks",
    "stuck", "backwards", "backward", "reversed", "weird", "odd", "strange",
    "bad", "wrongly", "instead", "supposed", "expected", "expecting",
    "actually", "apparently", "randomly", "sometimes", "suddenly", "still",
    "anymore", "properly", "correctly", "immediately", "unexpected",
    "unexpectedly", "definitely", "obviously", "basically", "literally",
    "looks", "looked", "seems", "seemed", "appears", "appeared", "showing",
    "shows", "shown", "reports", "reporting", "behaves", "behaving",
    "happens", "happening", "fails", "failing", "failed", "stopped",
    "working", "works", "worked",
}


def _query_terms(query: str) -> set:
    """Query terms for the RANKERS, filtered the same way the gate filters.

    The file gate drops `is`, `on`, `the`, `value` -- English stopwords and the
    renderer's own scaffolding -- and the rankers dropped nothing. So the same
    word was noise at stage one and signal at stage three, and the consequence
    was measurable: on the shelly case `RpcBinarySensor.is_on` beat the real bug
    25.1 to 13.6, and 23.0 of its 25.1 came from `is`, `on` and `value`. The
    symptom said "it's showing ... on my shelly"; the ranker read that as a
    query for the identifier `is_on`, which exists on every entity in the repo.

    A user's boilerplate is not inert in a codebase -- `value`, `state`, `set`,
    `on`, `is` are all real identifiers. Filtering the QUERY only: the index
    still holds every token, so a genuinely rare use still matches.
    """
    raw = set(split_identifier(query).split()) | {
        w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9\-]+", query)}
    return {t for t in raw
            if len(t) > 2 and t not in _STOP and t not in _SCAFFOLD
            and t not in _JUDGEMENT}


class LexicalIndex:
    """Inverted index over unit text: token -> the units containing it.

    What this changes and what it does not. Building it costs one pass over the
    corpus, exactly what the old scan cost -- so ONE cold query is no faster.
    What it removes is the repetition: scoring stopped being a walk over every
    unit and became a walk over the POSTING LISTS of the query terms only, so
    the work is proportional to how many units could possibly score above zero
    rather than to how big the repo is. A query of 6 terms against 38,000
    functions touches the few hundred that contain one of them.

    That matters because the ranker is called per query, and the fusion,
    multi-hypothesis and interactive paths all issue several against the same
    corpus. Amortised over q queries the cost goes from O(q * corpus) to
    O(corpus + q * hits).
    """

    __slots__ = ("units", "post", "idf")

    def __init__(self, units: List[Unit]):
        self.units = units
        post: Dict[str, List[int]] = {}
        for i, u in enumerate(units):
            # BOTH surfaces, weighted by IDF below. The context header was
            # excluded here for a real reason -- adding the repo path once made
            # every gated function say "media player" and lexical fell from rank
            # 5 to 56 -- but the cause was counting raw hits, so a token in
            # every unit scored like a token in three. IDF removes that: a term
            # present everywhere contributes ~0 and cannot distort anything,
            # while a rare one dominates.
            #
            # It has to be here, because the path is often the ONLY thing that
            # separates the answer from its neighbours. 200 Home Assistant
            # `async_setup_entry` functions render to near-identical English;
            # the single token that says which is meant -- `insteon` -- appears
            # nowhere but the header.
            for t in set((u.english + " " + u.context)
                         .lower().replace("\n", " ").split()):
                post.setdefault(t, []).append(i)
        self.post = post
        n = max(1, len(units))
        self.idf = {t: math.log(n / len(p)) + 1.0 for t, p in post.items()}

    def score(self, query: str, top_k: int = 10):
        import heapq
        qt = _query_terms(query)
        hits: Dict[int, float] = {}
        for t in qt:
            w = self.idf.get(t)
            if w is None:
                continue
            for i in self.post[t]:                  # dict lookup: O(1) per term
                hits[i] = hits.get(i, 0.0) + w
        if not hits:
            return []
        norm = 1.0 / (len(qt) ** 0.5 + 1e-9)
        # heapq.nlargest is O(n log k), not the O(n log n) of a full sort. Same
        # answer, and top_k is usually orders of magnitude below n.
        best = heapq.nlargest(top_k, hits.items(), key=lambda kv: kv[1])
        return [(self.units[i], c * norm) for i, c in best]


def rank_lexical(query: str, units: List[Unit], top_k: int = 10,
                 index: Optional["LexicalIndex"] = None):
    return (index or LexicalIndex(units)).score(query, top_k)


#: The renderer's loud operator vocabulary, lowercased. These are the tokens a
#: bug actually turns on -- `>` vs `>=`, `is None` vs `is not None` -- and the
#: HyDE hypotheses name them explicitly. In a flat bag of words they carry the
#: same weight as `the` and are diluted to nothing.
_OP_TOKENS = frozenset(
    w.lower() for w in
    ("EQUALS", "NOT-EQUALS", "LESS-THAN", "LESS-OR-EQUAL", "GREATER-THAN",
     "GREATER-OR-EQUAL", "CONTAINED-IN", "NOT-CONTAINED-IN", "IS-IDENTICAL",
     "IS-NOT-IDENTICAL", "IS-NONE", "IS-NOT-NONE", "TRUE", "FALSE", "NONE",
     "AND", "OR", "NOT", "plus", "minus", "times", "modulo",
     "TRUE-DIVIDED-BY", "FLOOR-DIVIDED-BY"))

_LIT_TEXT = re.compile(r'the text "([^"]*)"')
_LIT_VAL = re.compile(r"the value (\S+)")


class StructuralIndex:
    """A second surface: the same corpus scored on STRUCTURE, not aboutness.

    The embedder and the flat lexical bag both answer "what is this function
    about". That is the wrong question once the symptom has already narrowed to
    a component: `tessie` holds 14 functions called `async_setup_entry`, they
    are about the same thing, and the one with the bug differs by a single dict
    key. Aboutness cannot separate them; only detail can.

    So tokens are TYPED and weighted, instead of every word counting once:

      name     the function's own identifier -- what it is called
      literal  string and number constants   -- 'components_solar', 'repeat'
      operator IS-NONE, GREATER-OR-EQUAL, plus, minus -- what the bug flips
      path     repo location                 -- which component
      shape    async / nested / try / loop   -- the form the hypothesis claims
      ident    everything else in the body

    A literal that occurs twice in the repo and the word `data` are both one
    token to `LexicalIndex`; here the literal is worth 2.5x before IDF even
    applies. That is the whole difference.

    The weights below are a starting point, NOT a tuned result -- they are
    exposed so the eval can price them rather than inherit my guess.
    """

    WEIGHTS = {"name": 3.0, "literal": 2.5, "operator": 2.0,
               "path": 2.0, "shape": 1.5, "ident": 1.0}

    __slots__ = ("units", "post", "idf", "weights")

    def __init__(self, units: List[Unit], weights: Optional[dict] = None):
        self.units = units
        self.weights = dict(self.WEIGHTS, **(weights or {}))
        post: Dict[str, List[tuple]] = {}
        for i, u in enumerate(units):
            for tok, w in self._tokens(u).items():
                post.setdefault(tok, []).append((i, w))
        self.post = post
        n = max(1, len(units))
        self.idf = {t: math.log(n / len(p)) + 1.0 for t, p in post.items()}

    def _tokens(self, u: Unit) -> Dict[str, float]:
        """token -> the highest type weight it earns in this unit."""
        W = self.weights
        got: Dict[str, float] = {}

        def add(tok: str, w: float) -> None:
            tok = tok.lower()
            if len(tok) > 1 and got.get(tok, 0.0) < w:
                got[tok] = w

        body = u.english.replace("\n", " ")
        # name: the function's own identifier, and its enclosing class
        for piece in split_identifier(u.qname.replace(".", " ")).split():
            add(piece, W["name"])
        # path: which component this lives in
        for piece in split_identifier(
                os.path.splitext(u.file)[0].replace("/", " ")).split():
            add(piece, W["path"])
        # literals: the values a wrong-key or wrong-constant bug turns on
        for m in _LIT_TEXT.findall(body) + _LIT_VAL.findall(body):
            for piece in split_identifier(m).split():
                add(piece, W["literal"])
        # shape: what the hypothesis claims the function looks like
        head = u.english.split("\n", 1)[0]
        if head.startswith("an async "):
            add("shape-async", W["shape"])
        rest = u.english.split("\n")[1:]
        if any(" function " in ln for ln in rest):
            add("shape-nested", W["shape"])
        low = body.lower()
        if "catching" in low or " try" in low:
            add("shape-try", W["shape"])
        if "for each" in low or "while " in low:
            add("shape-loop", W["shape"])
        # operators, then everything else
        for w in body.split():
            lw = w.lower().strip(",:;()[]{}\"'")
            if not lw:
                continue
            add(lw, W["operator"] if lw in _OP_TOKENS else W["ident"])
        return got

    def score(self, query: str, top_k: int = 10):
        import heapq
        qt: Dict[str, float] = {t: 1.0 for t in _query_terms(query)}
        for tag, probe in (("shape-async", "async function"),
                           ("shape-nested", "nested function"),
                           ("shape-try", "catching"),
                           ("shape-loop", "for each")):
            if probe in query.lower():
                qt[tag] = 1.0
        hits: Dict[int, float] = {}
        for t in qt:
            w = self.idf.get(t)
            if w is None:
                continue
            for i, tw in self.post[t]:
                hits[i] = hits.get(i, 0.0) + w * tw
        if not hits:
            return []
        norm = 1.0 / (len(qt) ** 0.5 + 1e-9)
        best = heapq.nlargest(top_k, hits.items(), key=lambda kv: kv[1])
        return [(self.units[i], s * norm) for i, s in best]


def rank_structural(query: str, units: List[Unit], top_k: int = 10,
                    index: Optional["StructuralIndex"] = None,
                    weights: Optional[dict] = None):
    return (index or StructuralIndex(units, weights)).score(query, top_k)


def _pool_queries(sim):
    """Combine several hypotheses' similarities -- STANDARDISED, then max.

    A plain max over raw cosines is broken, and measurably so. Cosine magnitude
    is not comparable across queries: a GENERIC hypothesis ("a function async
    added to hass taking self: if value IS-NOT-NONE...") sits fairly close to
    every one of 200 sibling functions, while the SPECIFIC one ("my klik aan
    klik uit ... behaves as if nothing is configured") sits moderately close to
    exactly one. Max then picks the generic query's score for every unit, and
    the only query that could tell them apart is discarded.

    Measured on 201 near-identical functions: symptom alone ranks the answer 1;
    adding one generic hypothesis drops it to 201 -- dead last -- at every body
    length. The hypothesis that was supposed to help is what destroys it.

    Standardising each query's similarity distribution first makes them
    comparable: a query uniformly close to everything has near-zero spread and
    therefore contributes no discrimination, while a query with one clear peak
    keeps it. Then max means "the hypothesis most confident RELATIVE TO ITSELF",
    which is what max-pooling was always meant to express.
    """
    import numpy as np
    if sim.ndim == 1 or sim.shape[1] == 1:
        return sim.reshape(sim.shape[0])
    mu = sim.mean(axis=0, keepdims=True)
    sd = sim.std(axis=0, keepdims=True)
    return np.where(sd > 1e-6, (sim - mu) / (sd + 1e-9), 0.0).max(axis=1)


def head_text(u: Unit) -> str:
    """The identifying line: where this function lives and what it is called.

    Kept identical to the header `chunks_of` prepends, so the two fields agree
    about what "the header" is.
    """
    first = u.english.split("\n", 1)[0]
    return f"{u.context}: {first}" if u.context else first


def embed_heads(units: List[Unit], embed_fn, cache: Optional[str] = None,
                verbose: bool = True):
    """One short vector per unit for the header alone.

    WHY THIS EXISTS -- measured, not assumed. `klik_aan_klik_uit` is ~4 tokens
    of a ~130-token window. Mean pooling divides its contribution by the length
    of the document, so the single token that identifies the answer carries ~3%
    of the vector while the other 97% is shared with 730 sibling
    `async_added_to_hass` functions. Cosine cannot resolve that: the vector
    ranker put it at 109 while the lexical ranker, where the same token gets
    full IDF weight, put it at 1.

    Embedding the header on its own gives that signal a field of its own
    instead of an averaged-away tenth of one. It is cheap -- a header is ~15
    tokens against a ~200-token window -- and it leaves the body chunks and
    their cache keys untouched, so the existing vector cache stays valid.
    """
    return embed_texts([head_text(u) for u in units], embed_fn, cache,
                       verbose, "headers")


def rank_vector(queries, units: List[Unit], vecs, owner, embed_fn,
                top_k: int = 10, head_vecs=None, w_head: float = 0.0):
    """Best-window score per unit (see `chunks_of` for why max, not mean).

    `queries` may be several hypotheses. Guessing the wrong SHAPE is the failure
    that cost the first run: the HyDE described a setter and the bug lived in a
    getter, so it retrieved setters, faithfully. Several hypotheses, max-pooled,
    means one bad guess no longer sinks the query.
    """
    import numpy as np
    if isinstance(queries, str):
        queries = [queries]
    pref = getattr(embed_fn, "query_prefix", "") or ""
    qv = np.asarray(embed_fn([pref + q for q in queries]), dtype="float32")
    qv /= (np.linalg.norm(qv, axis=1, keepdims=True) + 1e-9)
    sims = _pool_queries(vecs @ qv.T)
    best: Dict[int, float] = {}
    where: Dict[int, int] = {}
    for (idx, off), sc in zip(owner, sims):
        if sc > best.get(idx, -2.0):
            best[idx] = float(sc)
            where[idx] = off
    # FIELD WEIGHTING. w_head=0 is exactly the old behaviour, so this is opt-in
    # and measurable rather than asserted.
    if head_vecs is not None and w_head > 0 and len(head_vecs):
        hs = _pool_queries(np.asarray(head_vecs) @ qv.T)
        for i in range(len(units)):
            if i in best:
                best[i] = (1.0 - w_head) * best[i] + w_head * float(hs[i])
            else:
                best[i] = w_head * float(hs[i])
                where[i] = 0
    ranked = sorted(best.items(), key=lambda kv: -kv[1])[:top_k]
    return [(units[i], sc, where[i]) for i, sc in ranked]


def auto_prior(anchors: List[str], root: str,
               files: Optional[List[str]] = None,
               weight: float = 0.9, max_files: int = 400) -> Dict[str, float]:
    """A file prior derived from the ANCHORS THEMSELVES. No model, no plan.

    `prior_boost` has existed for days and fires only when `--plans` supplies
    it, which means the one thing it is best at has been switched off in every
    run that did not have a hand-written plan file.

    It does not need a model. When a symptom says "hardware" and the repo has a
    directory called `hardware`, that IS a file prior -- the user named a
    location, and locations are the one part of a bug report that survives the
    vocabulary gap. `zha`, `netatmo`, `threshold` say WHERE; `off by one` and
    `reports off` say what happened, in words the code never uses.

    Measured motivation: `hardware/__init__.py::async_setup` ranked 115 and
    157 in two runs -- just outside 100, with lexical at 370, vector at 128 and
    structural at 118. All three rankers independently find it unremarkable,
    because it is boilerplate. Nothing INSIDE the function distinguishes it.
    The only thing that does is that `components/hardware/` holds about five
    files and the user typed the folder's name.

    Only directories small enough to be a real narrowing are used: boosting a
    folder of 400 files is not a prior, it is a rounding error with a cost.
    """
    if not anchors:
        return {}
    files = files if files is not None else walk_python(root)
    by_dir: Dict[str, int] = {}
    dirname: Dict[str, List[str]] = {}
    for f in files:
        rel = os.path.relpath(f, root).replace(os.sep, "/")
        d = rel.rsplit("/", 1)[0] if "/" in rel else ""
        if not d:
            continue
        by_dir[d] = by_dir.get(d, 0) + 1
        dirname.setdefault(d.rsplit("/", 1)[-1].lower(), []).append(d)
    out: Dict[str, float] = {}
    seen = set()
    for a in anchors:
        al = a.lower()
        for d in dirname.get(al, ()):
            if d in seen or by_dir.get(d, 0) > max_files:
                continue
            seen.add(d)
            out[d + "/"] = weight
    return out


def pin_files(files: List[str], prior: Dict[str, float], all_files: List[str],
              root: str = "", min_w: float = 0.9, cap: int = 200,
              verbose: bool = True) -> List[str]:
    """Admit files the query plan named, whether or not an anchor matched them.

    THE PRIOR HAS TO BE AN ADMIT RULE, NOT ONLY A MULTIPLIER.

    `prior_boost` applies the plan's file prior as a score multiplier during
    RANKING. That is worth nothing to a file the file gate already deleted --
    multiplying a rank that does not exist. Two of seven failures in the last
    realistic-phrasing run died at the file gate, and in both the plan named
    the right folder: the pipeline knew where to look and threw the answer away
    one stage before anything could use the knowledge.

    So a high-confidence prior key admits its files directly. This can only ADD
    candidates -- the gate's own ranking is untouched and nothing it kept is
    removed. The price is up to `cap` more files rendered per query, and
    rendering is the cheap stage; it buys cases no amount of ranking could
    reach, because they were not there to rank.

    `min_w` is deliberately high. A plan that admits on weak guesses is a plan
    that spends the whole budget hedging, and the floor at 0.85 in
    `prior_boost` already makes a wrong guess nearly free on the ranking side.
    A wrong guess HERE costs real work, so it must be a guess the planner
    actually committed to.
    """
    if not prior or not all_files:
        return files
    keys = [k.replace("\\", "/").lower().strip("/")
            for k, w in prior.items() if w >= min_w]
    keys = [k for k in keys if k]
    if not keys:
        return files
    have = {f.replace("\\", "/").lower() for f in files}
    extra = []
    for f in all_files:
        rel = os.path.relpath(f, root).replace(os.sep, "/") if root else f
        low = rel.lower()
        if f.replace("\\", "/").lower() in have or low in have:
            continue
        if any(k in low for k in keys):
            extra.append(f)
            if len(extra) >= cap:
                break
    if verbose and extra:
        print(f"      plan prior admitted {len(extra)} file(s) the gate "
              f"dropped ({', '.join(keys[:3])}"
              f"{' …' if len(keys) > 3 else ''})")
    return list(files) + extra


def link_boost(ranking, units: List[Unit], alpha: float = 0.6,
               top_k: Optional[int] = None):
    """Carry a data unit's score to the code it NAMES.

    Indexing module-level data made the user's vocabulary retrievable and made
    the answer WORSE -- measured, 8 -> 33 -- because a description that mentions
    `calibration` is not the bug; it is a signpost to the bug. Thirty-one new
    signposts simply crowded out the code.

    The link closes it, and it is a fact in the source, not a guess:

        "calibration": RpcBinarySensorDescription(
            translation_key="calibration",
            entity_class=RpcBluTrvBinarySensor,   <- this
        )

    Note what kind of edge that is. `RpcBluTrvBinarySensor` appears as a VALUE,
    not a call, so no call graph contains it; Home Assistant wires almost
    everything this way. What is needed is a references relation, which is
    cheap: the rendered English already spells the class name out in split
    form, so a data unit that mentions a class can be matched to that class's
    methods without any index at all.

    Widely-named symbols are damped by 1/sqrt(references) -- a base class named
    by forty descriptions would otherwise absorb all forty vocabularies and
    match everything, which is the file gate's summed-IDF failure again.
    """
    import heapq
    import math
    scored = {(u.file, u.qname): s for u, s in
              ((r[0], float(r[1])) for r in ranking)}
    keep = {(u.file, u.qname): u for u in (r[0] for r in ranking)}

    # class phrase -> the units that define or live inside that class
    owners: Dict[str, List[int]] = {}
    for i, u in enumerate(units):
        if "." not in u.qname:
            continue
        cls = u.qname.rsplit(".", 1)[0]
        phrase = split_identifier(cls.replace(".", " ")).lower()
        if len(phrase) > 3:
            owners.setdefault(phrase, []).append(i)
    if not owners:
        return list(ranking)[:top_k] if top_k else list(ranking)

    refs: Dict[int, float] = {}
    nref: Dict[str, int] = {}
    for u, s in ((r[0], float(r[1])) for r in ranking):
        if not u.english.startswith("the data"):
            continue
        low = u.english.lower()
        for phrase, idxs in owners.items():
            if phrase in low:
                nref[phrase] = nref.get(phrase, 0) + 1
                for i in idxs:
                    refs[i] = max(refs.get(i, 0.0), s)
    for i, s in refs.items():
        u = units[i]
        cls = u.qname.rsplit(".", 1)[0]
        phrase = split_identifier(cls.replace(".", " ")).lower()
        damp = 1.0 / math.sqrt(max(1, nref.get(phrase, 1)))
        k = (u.file, u.qname)
        scored[k] = scored.get(k, 0.0) + alpha * s * damp
        keep[k] = u
    n = top_k or len(scored)
    out = heapq.nlargest(n, scored.items(), key=lambda kv: kv[1])
    return [(keep[k], s) for k, s in out]


def folder_tree(files: List[str], root: str = "",
                max_files: int = 0) -> str:
    """A compact directory listing to hand an LLM, instead of every filename.

    18,468 paths is roughly half a million tokens: nobody is pasting that into a
    prompt. But the prior does not need the whole repo -- it only has to choose
    among what the FILE GATE already selected, which is ~400 files spanning a
    few dozen folders. That is a few hundred tokens.

    Grouping is pure compression, not summarisation -- EVERY file is listed,
    the repeated directory prefix is not. Measured on a 400-file gated set:

        full paths, one per line   4,297 tokens
        grouped by folder            887 tokens   <- identical information

    `max_files` defaults to 0 = NO TRUNCATION, deliberately. It was 12, which
    quietly dropped files from two folders and would have let the LLM rule out
    a file it was never shown -- an invisible recall hole, which is the failure
    this codebase keeps producing. Set it only for a pathological folder, and
    note that the "(+N more)" it emits is a real loss, not a formatting detail.
    """
    from collections import defaultdict
    by = defaultdict(list)
    for f in files:
        p = f.replace("\\", "/")
        if root:
            r = root.replace("\\", "/").rstrip("/") + "/"
            p = p[len(r):] if p.startswith(r) else p
        d, _, name = p.rpartition("/")
        by[d or "."].append(name[:-3] if name.endswith(".py") else name)
    out = []
    for d in sorted(by):
        names = sorted(set(by[d]))
        shown = names[:max_files] if max_files else names
        more = f" (+{len(names) - len(shown)} more)" if len(names) > len(shown) else ""
        out.append(f"{d}/: {' '.join(shown)}{more}")
    return "\n".join(out)


QUERY_PLAN_PROMPT = """\
A user reported this problem with a codebase:

  "{symptom}"

These are the only files that could plausibly be involved:

{tree}

Return JSON, nothing else:

{{"terms": ["..."],            // words a DEVELOPER would use for what the user
                               // described -- identifiers, API names, domain
                               // nouns. NOT the user's own words, and NOT
                               // judgement words like "wrong" or "broken".
 "prior": {{"folder/or/file": 0.0-1.0}}   // how likely the defect is in each.
                               // Weight folders you are unsure about near 0.5;
                               // only go below 0.2 when you are confident.
}}"""


def query_plan_prompt(symptom: str, files: List[str], root: str = "") -> str:
    """The prompt for the one LLM call this pipeline should make.

    Two things retrieval provably cannot do for itself, both measured on the
    shelly case (raw symptom = rank 30):

      TERMS  translate the user's vocabulary into the developer's. "showing
             some other setting" -> entity_description, device_class,
             translation_key. Worth rank 30 -> 3, and it still helped when the
             model guessed the platform WRONG.
      PRIOR  judge which files matter, which no ranker can do. Worth 3 -> 1.

    The listing is the GATED set, not the repo: 400 files as a folder tree is
    ~887 tokens, where 18,468 paths would be ~208,000. The cheap lexical stage
    exists precisely so the expensive judgement is asked a small question.

    Note what the prompt does NOT ask for: a hypothetical function body. That is
    what the HyDE hypotheses do today, and it is worth ~9 rank positions against
    this prompt's ~27, because a generic code shape matches all 1,500
    candidates equally.
    """
    return QUERY_PLAN_PROMPT.format(symptom=symptom.strip(),
                                    tree=folder_tree(files, root))


def parse_query_plan(text: str) -> Dict[str, object]:
    """Read the model's answer. Never raises -- a bad plan must degrade to no
    plan, because a query that fails because the LLM emitted prose is worse
    than a query that never asked."""
    out: Dict[str, object] = {"terms": [], "prior": {}}
    if not text:
        return out
    body = text.strip()
    i, j = body.find("{"), body.rfind("}")
    if i < 0 or j <= i:
        return out
    try:
        got = json.loads(body[i:j + 1])
    except ValueError:
        return out
    if not isinstance(got, dict):
        return out
    terms = got.get("terms")
    if isinstance(terms, list):
        out["terms"] = [str(t) for t in terms if isinstance(t, (str, int, float))]
    prior = got.get("prior")
    if isinstance(prior, dict):
        clean = {}
        for k, v in prior.items():
            try:
                clean[str(k)] = max(0.0, min(1.0, float(v)))
            except (TypeError, ValueError):
                continue
        out["prior"] = clean
    return out


def prior_boost(ranking, prior: Dict[str, float], floor: float = 0.85,
                top_k: Optional[int] = None):
    """Re-weight a ranking by a per-file prior, e.g. from an LLM given the
    file listing.

    This is not query expansion. Expansion adds words and hopes they land;
    a prior says "the answer is much more likely to be in binary_sensor.py than
    in climate.py" -- which is a judgement an LLM can make from filenames alone,
    and which retrieval cannot make at all. It attacks the twins directly: 19
    functions called `__init__` are indistinguishable to a text ranker and very
    distinguishable once you know which platform the user is describing.

    MULTIPLICATIVE WITH A FLOOR, and the floor is the whole design. A prior is
    high variance: an LLM that guesses the platform right is worth a lot, and
    one that guesses confidently wrong is worth less than nothing. Measured on
    the shelly case (flat = rank 3):

        floor   right prior   wrong prior
         0.25         1            61      <- worse than no prior at all
         0.55         1            13
         0.70         1            10
         0.85         1             6      <- full upside, bounded downside
         0.95         2             4      <- too timid, upside gone

    So 0.85: a prior of 0 still keeps 85% of the score. The best case is
    unchanged and the worst case is a handful of positions instead of losing the
    case. Without a floor this is a trap -- at 0.25 a wrong guess is twenty
    times worse than not asking the LLM at all.

    `prior` keys are matched as path substrings, so "binary_sensor" covers
    "components/shelly/binary_sensor.py" without the caller knowing full paths.
    """
    import heapq
    out = []
    for row in ranking:
        u, s = row[0], float(row[1])
        f = u.file.replace("\\", "/").lower()
        # MOST SPECIFIC KEY WINS, not the highest weight. A hierarchical prior
        # has both folders and files in it, and a bare name is ambiguous:
        # "climate" is a component folder AND a platform file inside every
        # other component. Taking the max weight let a folder judgement about
        # `components/climate/` silently demote `shelly/climate.py`. The longest
        # matching key is the most specific statement the LLM made, so it wins.
        w, best = None, -1
        for key, val in prior.items():
            k = key.replace("\\", "/").lower().strip("/")
            if k and k in f and len(k) > best:
                best, w = len(k), val
        w = 0.5 if w is None else max(0.0, min(1.0, w))
        out.append((u, s * (floor + (1.0 - floor) * w)))
    n = top_k or len(out)
    return heapq.nlargest(n, out, key=lambda t: t[1])


def fuse_scores(*rankings, weights=None, top_k: int = 10):
    """Fusion that keeps CONFIDENCE instead of discarding it.

    RRF throws the scores away and keeps only positions, which is right when
    you are fusing many systems of similar quality and incomparable scales --
    the setting it was designed for. Here there are two systems of very
    different quality, and the cost is visible: on ha_core the vector ranker put
    the answer at #1 for eight cases and RRF pushed several of them out of the
    top 5, because a lexical rank of 806 for the same function counts exactly as
    much as a lexical rank of 11. "Ranked highly by one, badly by the other"
    and "ranked mid by both" become indistinguishable.

    Each ranking is min-maxed over what it returned, so the scales become
    comparable without pretending a cosine and an IDF sum mean the same thing,
    and a unit missing from a ranking contributes 0 -- the same assumption RRF
    makes implicitly by giving it no reciprocal at all.

    Which of the two wins is an empirical question, so both are kept and the
    eval reports them side by side rather than one being asserted.
    """
    import heapq
    acc: Dict[tuple, float] = {}
    keep: Dict[tuple, Unit] = {}
    ws = list(weights) if weights else [1.0] * len(rankings)
    for w, ranking in zip(ws, rankings):
        vals = [float(r[1]) for r in ranking]
        if not vals:
            continue
        lo, hi = min(vals), max(vals)
        span = (hi - lo) or 1.0
        for row in ranking:
            u = row[0]
            key = (u.file, u.qname)
            acc[key] = acc.get(key, 0.0) + w * ((float(row[1]) - lo) / span)
            keep[key] = u
    out = heapq.nlargest(top_k, acc.items(), key=lambda kv: kv[1])
    return [(keep[q], sc) for q, sc in out]


def fuse_best(*rankings, k: int = 60, top_k: int = 10):
    """Rank by the BEST position any ranker gave, RRF as the tie-break.

    Aimed at the one failure the ha_core run actually shows. Every case that
    fell out of the fused top 10 -- 9, 14, 17 -- was placed at 8, 6 and 2 by the
    vector ranker and at 806, 307 and 193 by the lexical one. Additive fusion
    cannot express "one of these two is confident and the other has no idea";
    it averages, and the confident answer lands at 34, 15 and 20.

    Taking the best rank says: if any ranker is sure, that is worth acting on.
    The RRF tie-break keeps agreement meaningful among equals, so a function
    both rankers like still beats one only a single ranker likes at the same
    position. Scale-free -- it never compares a cosine to an IDF sum, which is
    what made normalised-sum fusion perform WORSE than RRF on exactly the shape
    it was written to fix.

    It costs the cases where both rankers are mediocre but agree: two mid ranks
    no longer add up to a good one. Whether that trade is positive is the eval's
    call, which is why all three fusions are reported side by side.
    """
    import heapq
    best: Dict[tuple, int] = {}
    rrf: Dict[tuple, float] = {}
    keep: Dict[tuple, Unit] = {}
    for ranking in rankings:
        for pos, row in enumerate(ranking, 1):
            u = row[0]
            key = (u.file, u.qname)
            if pos < best.get(key, 1 << 30):
                best[key] = pos
            rrf[key] = rrf.get(key, 0.0) + 1.0 / (k + pos)
            keep[key] = u
    out = heapq.nsmallest(top_k, best.items(),
                          key=lambda kv: (kv[1], -rrf[kv[0]]))
    return [(keep[q], 1.0 / p) for q, p in out]


def fuse_rrf(*rankings, k: int = 60, top_k: int = 10):
    """Reciprocal-rank fusion. Worth keeping: on the volumio case lexical had
    the target at #5 and vector at #14, and fusing put it at #1 -- a function
    ranked solidly by BOTH beats one ranked highly by only one."""
    import heapq
    # Keyed by (file, qname), not qname alone. `shuffle` occurs in 21 files in
    # ha_core and `Volumio.shuffle` is not unique either once two components
    # share a class name -- keying on the bare qname silently MERGED distinct
    # functions, adding their reciprocal ranks together and keeping whichever
    # Unit happened to be written last. That is a wrong answer, not a slow one.
    score: Dict[tuple, float] = {}
    keep: Dict[tuple, Unit] = {}
    for ranking in rankings:
        for pos, row in enumerate(ranking, 1):
            u = row[0]
            key = (u.file, u.qname)
            score[key] = score.get(key, 0.0) + 1.0 / (k + pos)
            keep[key] = u
    out = heapq.nlargest(top_k, score.items(), key=lambda kv: kv[1])
    return [(keep[q], sc) for q, sc in out]


def rank(query: str, units: List[Unit], embed_fn=None, top_k: int = 10):
    """Back-compat single entry point."""
    if embed_fn is None:
        return rank_lexical(query, units, top_k)
    vecs, owner = embed_units(units, embed_fn, verbose=False)
    return [(u, s) for u, s, _ in
            rank_vector(query, units, vecs, owner, embed_fn, top_k)]


def rank_two_stage(queries, units: List[Unit], embed_fn,
                   cache: Optional[str] = None, stage2: int = 300,
                   top_k: int = 10, verbose: bool = True,
                   router_fn=None, w_head: float = 0.0):
    """Rank with an optional cheap first pass.

    TWO MODELS OVER THE SAME TEXT -- not two texts through one model. `router_fn`
    (a static model2vec embedder, ~500x cheaper and no forward pass) scores every
    unit on the FULL English; `embed_fn` then re-ranks the top `stage2` on that
    identical text. Stage 1 never sees less than stage 2 does, so the only thing
    traded is model capacity, not information.

    That is the fix for the summary router: there, stage 1 read a compressed
    version and could drop the answer over something it had been prevented from
    seeing. Here it reads everything, just through a weaker lens.

    Without `router_fn` and with `stage2=0` this is a plain full pass, which is
    what the eval uses as the honest baseline.
    """
    import numpy as np
    if isinstance(queries, str):
        queries = [queries]

    def _qv(fn):
        pref = getattr(fn, "query_prefix", "") or ""
        v = np.asarray(fn([pref + q for q in queries]), dtype="float32")
        return v / (np.linalg.norm(v, axis=1, keepdims=True) + 1e-9)

    if not stage2 or stage2 >= len(units) or router_fn is None:
        vecs, owner = embed_units(units, embed_fn, cache, verbose)
        hv = (embed_heads(units, embed_fn, cache, verbose)
              if w_head > 0 else None)
        return rank_vector(queries, units, vecs, owner, embed_fn, top_k,
                           head_vecs=hv, w_head=w_head)

    if verbose:
        print(f"  stage 1: routing {len(units)} function(s) on full text "
              f"with the static model", flush=True)
    svecs = embed_texts([u.english for u in units], router_fn, cache, verbose,
                        "units (static)")
    coarse = _pool_queries(svecs @ _qv(router_fn).T)
    keep = list(np.argsort(coarse)[::-1][:stage2])
    survivors = [units[i] for i in keep]

    if verbose:
        print(f"  stage 2: full model on the top {len(survivors)}", flush=True)
    vecs, owner = embed_units(survivors, embed_fn, cache, verbose)
    hv = (embed_heads(survivors, embed_fn, cache, verbose)
          if w_head > 0 else None)
    return rank_vector(queries, survivors, vecs, owner, embed_fn, top_k,
                       head_vecs=hv, w_head=w_head)


def main():
    p = argparse.ArgumentParser(description="Render Python as English logic.")
    p.add_argument("path", help="file or directory")
    p.add_argument("--mode", choices=("words", "opaque"), default="words",
                   help="identifier rendering: split words (default) or SYM_n")
    p.add_argument("--out", help="write the index as JSON here")
    p.add_argument("--query", action="append", default=[],
                   help="an expected-code hypothesis (HyDE). Repeatable: give "
                        "several shapes (getter, setter, dict-read) and the "
                        "best-matching one wins per function.")
    p.add_argument("--top", type=int, default=10)
    p.add_argument("--show", metavar="QNAME", help="print one unit's English")
    p.add_argument("--model", nargs="?", const="all-MiniLM-L6-v2",
                   help="embed with this sentence-transformers model "
                        "(default all-MiniLM-L6-v2)")
    p.add_argument("--compare", action="store_true",
                   help="show lexical vs vector vs fused side by side")
    p.add_argument("--no-cache", action="store_true")
    p.add_argument("--no-func-gate", action="store_true",
                   help="skip the per-function keyword filter (embeds every "
                        "function in the gated files) — use it to measure what "
                        "the filter costs in recall")
    p.add_argument("--func-keep", type=int, default=FUNC_KEEP,
                   help="max functions the keyword filter may keep")
    p.add_argument("--skip-tests", action="store_true",
                   help="exclude test files from the corpus (big speedup on "
                        "ha_core; a recall trade, see walk_python)")
    p.add_argument("--no-gate", action="store_true",
                   help="skip the FTS5 file gate (render/embed EVERYTHING) — "
                        "use it to measure what the gate costs in recall")
    p.add_argument("--anchor", action="append", default=[],
                   help="extra anchor term for the gate; repeatable")
    p.add_argument("--symptom",
                   help="the USER's words. Anchors come from here, not from "
                        "--query: --query is written to look like code, so it "
                        "contributes ubiquitous terms (self, call, function) "
                        "that match every file and gate nothing.")
    p.add_argument("--find", metavar="QNAME",
                   help="report the RANK of this function in each ranking — "
                        "the eval instrument. Without it you are eyeballing a "
                        "top-15 and calling it a result.")
    p.add_argument("--chunk-lines", type=int, default=CHUNK_LINES,
                   help="lines per embedded window (bigger = fewer chunks)")
    p.add_argument("--max-seq", type=int, default=192,
                   help="model token window; smaller is faster")
    p.add_argument("--router", metavar="MODEL2VEC_ID",
                   help="static stage-1 model, e.g. minishlab/potion-base-8M. "
                        "Ranks everything on the SAME text ~500x cheaper; the "
                        "real model then re-ranks the top --stage2.")
    p.add_argument("--device", choices=("auto", "cpu", "cuda"), default="auto",
                   help="auto detects a real GPU and falls back to cpu")
    p.add_argument("--max-files", type=int, default=1200,
                   help="hard cap on files kept by the gate, ranked by anchor "
                        "rarity (0 = no cap). This is what bounds the cost of "
                        "everything downstream.")
    p.add_argument("--max-df", type=float, default=0.15,
                   help="drop anchors present in more than this fraction of "
                        "files (default 0.15)")
    a = p.parse_args()

    import time
    queries = list(a.query or [])
    a_query = " ".join(queries)          # for the lexical ranker + display
    all_py = walk_python(a.path, skip_tests=a.skip_tests)
    files = all_py

    if queries and not a.no_gate and os.path.isdir(a.path):
        t0 = time.time()
        gate = FileGate(_cache_path(a.path, "gate", a.mode).replace(".npz", ".db"))
        idx, skipped = gate.sync(all_py)
        total, withfn = gate.stats()
        # Anchors come from the SYMPTOM (the user's domain words), never from
        # the HyDE --query, which is deliberately code-shaped and therefore
        # full of terms every file contains.
        raw_anchors = anchors_from(a.symptom or a_query, a.anchor)
        anchors = gate.select_anchors(raw_anchors, max_df=a.max_df)
        files = gate.candidates_ranked(anchors, cap=a.max_files)
        print(f"gate: {len(all_py)} .py file(s) -> {withfn} with functions -> "
              f"{len(files)} matching an anchor "
              f"({100 * (1 - len(files) / max(1, len(all_py))):.1f}% dropped) "
              f"in {time.time() - t0:.1f}s "
              f"[{idx} indexed, {skipped} unchanged]")
        print(f"      anchors: {', '.join(anchors[:12])}"
              f"{' …' if len(anchors) > 12 else ''}")
        if not files:
            print("      no file matched — falling back to the full set rather "
                  "than answering from nothing.")
            files = all_py

    units, sym = build_index(a.path, a.mode, only_files=files)
    if queries and not a.no_func_gate and len(units) > a.func_keep:
        fg = FunctionGate(_cache_path(a.path, "fgate", a.mode)
                          .replace(".npz", ".db"))
        fg.index(units)
        units = fg.survivors(units, expand_terms(a.symptom or a_query, a.anchor),
                             cap=a.func_keep)
    print(f"{len(units)} function(s), {len(sym.to_token)} distinct identifier(s)")

    if a.show:
        for u in units:
            if u.qname == a.show or u.qname.endswith("." + a.show):
                print(f"\n--- {u.qname}  ({u.file}:{u.line}-{u.end_line})\n")
                print(u.english)
                break
        else:
            print(f"no function named {a.show!r}")

    if queries:
        import time
        for qi, q in enumerate(queries, 1):
            print(f"\nhypothesis {qi}/{len(queries)}: {q[:150]!r}")
        print()
        lex = rank_lexical(a_query, units, a.top)

        if not a.model:
            for i, (u, s) in enumerate(lex, 1):
                print(f"{i:>3}. {s:6.3f}  {u.qname}  ({u.file}:{u.line})")
        else:
            t0 = time.time()
            globals()["CHUNK_LINES"] = a.chunk_lines
            embed = load_embedder(a.model, max_seq=a.max_seq,
                                  device=None if a.device == "auto" else a.device)
            print(f"  loaded {a.model} in {time.time()-t0:.1f}s")
            cache = (None if a.no_cache else
                     _cache_path(a.path, "vec", a.mode).replace(".npz", ".db"))
            t0 = time.time()
            vecs, owner = embed_units(units, embed, cache)
            print(f"  corpus ready in {time.time()-t0:.1f}s")
            t0 = time.time()
            vec = rank_vector(queries, units, vecs, owner, embed, a.top)
            print(f"  query ranked in {(time.time()-t0)*1000:.0f}ms\n")

            if not a.compare:
                for i, (u, s, off) in enumerate(vec, 1):
                    print(f"{i:>3}. {s:6.3f}  {u.qname}  "
                          f"({u.file}:{u.line}, best window +{off})")
            else:
                fused = fuse_rrf(lex, vec, top_k=a.top)
                w = 46
                print(f"{'LEXICAL (baseline)':<{w}}{'VECTOR':<{w}}FUSED")
                print("-" * (w * 2 + 30))
                for i in range(a.top):
                    def cell(rows, i):
                        if i >= len(rows):
                            return ""
                        r = rows[i]
                        return f"{r[1]:5.3f} {r[0].qname}"[:w - 2]
                    print(f"{cell(lex,i):<{w}}{cell(vec,i):<{w}}"
                          f"{cell(fused,i)}")
                if a.find:
                    full_lex = rank_lexical(" ".join(queries), units, len(units))
                    full_vec = rank_vector(queries, units, vecs, owner, embed,
                                           len(units))
                    full_fus = fuse_rrf(full_lex, full_vec, top_k=len(units))
                    hits = [u for u in units if is_target(u)]
                    print(f"\n--- rank of {a.find!r} among {len(units)} functions "
                          f"({len(hits)} match) ---")
                    for h in hits[:8]:
                        print(f"  {h.file}:{h.line}")
                    # "Volumio.shuffle" is ambiguous when 21 functions are
                    # named shuffle -- the first run reported vector #1 for a
                    # TEST MOCK and called it the target. Accept
                    # "path_fragment::name" so a ground-truth site is exact.
                    want_file, _, want_name = a.find.rpartition("::")

                    def is_target(u):
                        if want_file and want_file.replace("/", os.sep).lower() \
                                not in u.file.lower():
                            return False
                        return u.qname == want_name or \
                            u.qname.endswith("." + want_name)

                    def deep(rows, label):
                        for i, r in enumerate(rows, 1):
                            if is_target(r[0]):
                                return f"  {label:<8} #{i}  ({r[0].file})"
                        return f"  {label:<8} ABSENT (gate dropped its file?)"
                    print(deep(full_lex, "lexical"))
                    print(deep(full_vec, "vector"))
                    print(deep(full_fus, "fused"))
                print("\nIf VECTOR does not beat LEXICAL here, the model is not "
                      "earning its latency — check truncation first "
                      f"(limit {getattr(embed,'max_seq_length',None)} tokens, "
                      f"chunk {CHUNK_LINES} lines/{CHUNK_OVERLAP} overlap).")

    if a.out:
        with open(a.out, "w", encoding="utf-8") as fh:
            json.dump({"units": [asdict(u) for u in units],
                       "symbols": sym.as_dict(), "mode": a.mode}, fh, indent=1)
        print(f"\nwrote {a.out}")


if __name__ == "__main__":
    main()
