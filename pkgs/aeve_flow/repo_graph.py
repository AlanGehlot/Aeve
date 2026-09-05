"""
Repo-level graph: the cross-file dimension of aeve_flow's Block/Construct graph.

aeve_flow's per-file graph (`cpg.py` / `cpg_ts.py`) is a recursive, path-addressed
scope tree rooted at ONE module. Its whole shape already generalises upward: put a
`repo` Block above the per-file `module` Blocks and the same `walk()`/`flatten()`
traversal spans the entire touched fileset -- for free, in every language the
config-driven tree-sitter frontend already covers, feeding the SAME overlap +
safe_edit machinery unchanged.

This module adds that one nesting level, plus the queries the DAG verifier needs:

  * find_references(name)  -- every call / constructor / attribute site that uses
    a symbol, across all files, matched with LANGUAGE-AWARE EXACT TOKENS (not a
    raw `\\b` regex): identifier char classes are per-language, so `empty?`,
    `save!`, and kebab `save-expense` match whole and never split. This is the
    reverse of aeve_read's forward relations -- the BLAST RADIUS of a rename.
  * resolve_calls()        -- bind each call to a definition using SCOPE DISTANCE
    (same-file, or imported, or globally-unique). It flags a wire break only with
    high confidence: a `from mod import x` whose repo `mod` lacks `x`, a
    `mod.x()` on a repo module lacking `x`, or a bare call defined NOWHERE. An
    external import (`from itertools import chain`) is resolved, not flagged, so
    ordinary third-party calls are never false positives.

HONEST SCOPE: still NAME/STRUCTURE level. A method/attribute on a *variable*
receiver whose type we can't see (`commit.parent`, `self.x()`) is matched by name
for references (good recall) but NOT flagged as a wire break (that needs type
inference -- the batch type-check layer does that on top). Recall over precision
for references; precision over recall for wire-breaks (err toward silence).
"""
from __future__ import annotations

import ast
import builtins as _builtins
import os
import re
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Set, Tuple

# Every real Python builtin (object, bytearray, bytes, ConnectionError,
# ValueError, ...) -- so a bare builtin call is never mistaken for a wire break.
_PY_BUILTINS = frozenset(dir(_builtins))

from .canon import Construct, CALL
from .cpg import Block, build_cpg

_LANG_BY_EXT = {
    ".py": "python", ".js": "javascript", ".jsx": "javascript",
    ".ts": "typescript", ".tsx": "typescript", ".go": "go", ".rs": "rust",
    ".java": "java", ".c": "c", ".h": "c", ".cpp": "cpp", ".cc": "cpp",
    ".hpp": "cpp", ".rb": "ruby", ".ex": "elixir", ".exs": "elixir",
    ".cr": "crystal", ".clj": "clojure", ".cljs": "clojure", ".scm": "scheme",
    ".lisp": "commonlisp", ".php": "php", ".cs": "csharp",
}


def lang_of(path: str) -> str:
    return _LANG_BY_EXT.get(os.path.splitext(path)[1].lower(), "")


# --------------------------------------------------------------------------- #
# Language-aware identifiers  (fix #3)
# --------------------------------------------------------------------------- #
_BASE_ID = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")
# extra chars that are part of an identifier in these languages (NOT `.`/`/`,
# which stay as member-access delimiters so attribute detection still works)
_EXTRA_ID = {
    "ruby": "?!", "elixir": "?!", "crystal": "?!",
    "clojure": "-?!*+<>=", "scheme": "-?!*+<>=", "commonlisp": "-?!*+<>=",
}


def _idset(lang: str) -> Set[str]:
    return _BASE_ID | set(_EXTRA_ID.get(lang, ""))


def _tokens(text: str, lang: str):
    """Yield (token, start, end) for maximal identifier runs in `lang`."""
    idset = _idset(lang)
    i, n = 0, len(text)
    while i < n:
        if text[i] in idset:
            j = i
            while j < n and text[j] in idset:
                j += 1
            tok = text[i:j]
            if not tok.isdigit():
                yield tok, i, j
            i = j
        else:
            i += 1


def _bare(name: Optional[str]) -> str:
    """last member component of a callee: `self.setup` -> setup, `a::b` -> b,
    `empty?` -> empty? (suffix kept)."""
    if not name:
        return ""
    s = name.split("(", 1)[0].strip().replace("::", ".").replace("->", ".")
    return s.rsplit(".", 1)[-1].strip()


# --------------------------------------------------------------------------- #
# Build the repo root
# --------------------------------------------------------------------------- #
def _relabel(block: Block, old_prefix: str, new_prefix: str) -> None:
    def fix(p: str) -> str:
        if p == old_prefix:
            return new_prefix
        if p.startswith(old_prefix + "/"):
            return new_prefix + p[len(old_prefix):]
        return p
    for b in block.walk():
        b.path = fix(b.path)
        if b.parent:
            b.parent = fix(b.parent)
        for n in b.nodes:
            n.path = fix(n.path)
            n.scope = fix(n.scope)


def _module_key(rel: str) -> str:
    """`pkg/storage.py` -> `storage` (last component, no extension)."""
    base = os.path.splitext(rel)[0].replace("\\", "/")
    return base.rsplit("/", 1)[-1]


@dataclass
class RepoGraph:
    root: Block
    files: Dict[str, Block] = field(default_factory=dict)     # relpath -> module Block
    coverage: Dict[str, str] = field(default_factory=dict)    # relpath -> reason
    imports_from: Dict[str, Dict[str, str]] = field(default_factory=dict)  # file -> {name: module}
    imported_names: Dict[str, Set[str]] = field(default_factory=dict)      # file -> names in scope
    module_files: Dict[str, str] = field(default_factory=dict)  # module key -> relpath
    module_heads: Dict[str, Dict[str, str]] = field(default_factory=dict)  # file -> {alias: repo relpath}
    file_defs: Dict[str, Set[str]] = field(default_factory=dict)  # file -> def/class names
    file_binds: Dict[str, Set[str]] = field(default_factory=dict)  # file -> ALL module-level bound names

    def walk(self) -> List[Block]:
        return self.root.walk()

    def flatten(self) -> List[Construct]:
        return self.root.flatten()


def _repo_tops(repo_relpaths: Set[str]) -> Set[str]:
    """Top-level import roots the repo owns. For a packaged repo (`httpie/...`)
    that is the package dir names; for a flat repo it is the module basenames.
    Used to tell an absolute import of a REPO module (`from httpie.utils import`)
    apart from a third-party one (`from urllib.parse import`)."""
    tops: Set[str] = set()
    for r in repo_relpaths:
        parts = r.split("/")
        if len(parts) > 1:
            tops.add(parts[0])
        else:
            tops.add(os.path.splitext(parts[0])[0])
    return tops


def _cand_paths(comps: List[str]) -> Tuple[str, str]:
    """(module.py, package/__init__.py) candidate relpaths for dotted comps."""
    joined = "/".join(comps)
    return joined + ".py", joined + "/__init__.py"


def _resolve_relimport(cur_rel: str, level: int, module: str,
                       repo_relpaths: Set[str]) -> Optional[str]:
    """Target repo relpath for a RELATIVE import (`from ..pkg.mod import x`),
    or None. `level` is the dot count; `module` the text after the dots."""
    parts = cur_rel.split("/")
    pkg = parts[:-1]                       # package dir of the importing file
    if level - 1 > len(pkg):
        return None
    base = pkg[: len(pkg) - (level - 1)]
    comps = base + (module.split(".") if module else [])
    if not comps:
        return None
    mod_py, pkg_init = _cand_paths(comps)
    if mod_py in repo_relpaths:
        return mod_py
    if pkg_init in repo_relpaths:
        return pkg_init
    return None


def _abs_repo_path(module: str, repo_relpaths: Set[str],
                   repo_tops: Set[str]) -> Optional[str]:
    """Target repo relpath for an ABSOLUTE import that refers to a REPO module
    (`from httpie.utils import x`, or flat `import errors`), else None. An
    absolute import whose head isn't a repo top (stdlib/third-party) returns
    None -- it stays opaque and never collides with a same-named repo file."""
    comps = module.split(".")
    if not comps or comps[0] not in repo_tops:
        return None
    mod_py, pkg_init = _cand_paths(comps)
    if mod_py in repo_relpaths:
        return mod_py
    if pkg_init in repo_relpaths:
        return pkg_init
    # flat repo: `import errors` where errors.py sits at top level
    if len(comps) == 1 and comps[0] + ".py" in repo_relpaths:
        return comps[0] + ".py"
    return None


def _py_imports_resolved(src: str, cur_rel: str, repo_relpaths: Set[str],
                         repo_tops: Set[str]
                         ) -> Tuple[Dict[str, str], Set[str], Dict[str, str]]:
    """Return (frm, names, heads):
       frm    {name: target repo relpath} for names imported FROM a repo module
       names  every imported simple name (opaque suppression set)
       heads  {alias: target repo relpath} for repo MODULES bound in scope
              (so only `mod.attr()` where `mod` is a real in-scope repo module
              is ever checked for a seam break).
    A stdlib / third-party import contributes ONLY to `names`."""
    frm: Dict[str, str] = {}
    names: Set[str] = set()
    heads: Dict[str, str] = {}
    try:
        tree = ast.parse(src)
    except Exception:
        return frm, names, heads
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level and node.level > 0:
                base_tgt = _resolve_relimport(cur_rel, node.level, module,
                                              repo_relpaths)
                pkg_comps = (cur_rel.split("/")[:-1]
                             [: len(cur_rel.split("/")) - 1 - (node.level - 1)]
                             + (module.split(".") if module else []))
            else:
                base_tgt = _abs_repo_path(module, repo_relpaths, repo_tops) \
                    if module else None
                pkg_comps = module.split(".") if module else []
            for a in node.names:
                nm = a.asname or a.name
                names.add(nm)
                if a.name == "*":
                    continue
                # `from pkg import sub` where sub is itself a repo SUBMODULE
                sub_py, sub_init = _cand_paths(pkg_comps + [a.name])
                if sub_py in repo_relpaths:
                    heads[nm] = sub_py
                    frm[nm] = sub_py
                elif sub_init in repo_relpaths:
                    heads[nm] = sub_init
                    frm[nm] = sub_init
                elif base_tgt:
                    frm[nm] = base_tgt      # a name defined in the repo module
        elif isinstance(node, ast.Import):
            for a in node.names:
                alias = a.asname or a.name
                head = alias.split(".")[0]
                names.add(head)
                tgt = _abs_repo_path(a.name, repo_relpaths, repo_tops)
                if tgt:
                    heads[alias] = tgt      # e.g. `import httpie.utils as u`
    return frm, names, heads


def _ts_imports(src: str, lang: str) -> Set[str]:
    """Best-effort imported-name set for non-Python langs (suppression only)."""
    names: Set[str] = set()
    try:
        from tree_sitter_language_pack import get_parser
        b = src.encode("utf-8")
        tree = get_parser(lang).parse(b)
    except Exception:
        return names

    def is_import(t: str) -> bool:
        return any(k in t for k in ("import", "require", "use_decl", "use_clause",
                                    "using", "include", "package_clause"))

    def walk(node, inside):
        t = node.type
        here = inside or is_import(t)
        if here and ("ident" in t or t in ("identifier", "dotted_name",
                                           "scoped_identifier", "namespace",
                                           "field_identifier")):
            tok = b[node.start_byte:node.end_byte].decode("utf-8", "replace")
            names.add(tok.replace("::", ".").rsplit(".", 1)[-1])
        for c in node.children:
            walk(c, here)

    walk(tree.root_node, False)
    return names


def build_repo(files: Dict[str, str],
               frontend: Optional[Callable] = None) -> RepoGraph:
    """`files`: {relpath: source}. One `repo` Block over per-file module Blocks,
    globally-unique paths, plus the import/def indices resolution needs. Never
    raises on a bad file -- it is skipped and its reason recorded."""
    root = Block(name="repo", kind="repo", path="repo")
    rg = RepoGraph(root=root)
    _py_src: Dict[str, str] = {}
    for rel, src in files.items():
        lang = lang_of(rel)
        if not lang:
            continue
        fid = f"file:{rel}"
        mod: Optional[Block] = None
        reason = "ok"
        try:
            if lang == "python":
                mod = build_cpg(src)
            else:
                from .cpg_ts import build_graph_safe
                mod, ok, reason, _stats = build_graph_safe(src, lang)
                if not ok:
                    mod = None
        except Exception as e:
            mod, reason = None, f"parse failed: {e}"
        rg.coverage[rel] = reason
        if mod is None:
            continue
        _relabel(mod, "module", fid)
        mod.name, mod.parent = rel, "repo"
        for n in mod.flatten():
            setattr(n, "file", rel)
            setattr(n, "lang", lang)
        root.children.append(mod)
        rg.files[rel] = mod
        rg.module_files[_module_key(rel)] = rel
        # non-Python imports resolve now (suppression-only, best effort); Python
        # imports are resolved in a SECOND pass below, once every repo relpath is
        # known -- so a relative/same-package import can be resolved to the actual
        # repo file instead of a bare basename that collides with stdlib.
        if lang != "python":
            rg.imports_from[rel] = {}
            rg.imported_names[rel] = _ts_imports(src, lang)
        else:
            _py_src[rel] = src

    # per-file defined names (functions/classes) -- keyed by the REAL relpath
    # from rg.files, never parsed out of the node path (which is ambiguous once
    # a relpath contains a subdirectory, e.g. `mini_redis/errors.py`).
    for rel, mod in rg.files.items():
        for b in mod.walk():
            if b.kind in ("function", "class"):
                rg.file_defs.setdefault(rel, set()).add(b.name)
        # ALL module-level bound names: defs/classes PLUS names bound by a
        # top-level assignment (`parse_auth = ArgType(...)`, `CLI_TASKS = {...}`)
        # or a module-level variable. A callable/name exposed by assignment is a
        # real export, so `from mod import parse_auth` must not read as a break.
        binds = set(rg.file_defs.get(rel, set()))
        binds.update(getattr(mod, "variables", {}).keys())
        for nd in mod.nodes:                        # module-scope nodes only
            if getattr(nd, "kind", "") == "assign" and getattr(nd, "target", None):
                tgt = str(nd.target).split("[", 1)[0].split(".", 1)[0].strip()
                if tgt.isidentifier():
                    binds.add(tgt)
        rg.file_binds[rel] = binds

    # Python import resolution (second pass): resolve every from/import to the
    # REPO file it actually refers to, distinguishing repo modules from stdlib /
    # third-party ones. Only repo-resolved names populate `imports_from`
    # (checked for mismatches) and `module_heads` (module names in scope for
    # `mod.attr()`); everything else is opaque and lives only in `imported_names`
    # (suppression). This is what stops `import json` / `from urllib.parse import
    # urlsplit` from colliding with a repo file named json.py / parse.py.
    repo_relpaths = set(rg.files.keys())
    repo_tops = _repo_tops(repo_relpaths)
    for rel, src in _py_src.items():
        frm, names, heads = _py_imports_resolved(src, rel, repo_relpaths, repo_tops)
        rg.imports_from[rel] = frm
        rg.imported_names[rel] = names
        rg.module_heads[rel] = heads
    return rg


# --------------------------------------------------------------------------- #
# Definition index
# --------------------------------------------------------------------------- #
def _file_of_path(path: str) -> str:
    if path.startswith("file:"):
        return path[5:].split("/", 1)[0]
    return ""


def def_index(rg: RepoGraph) -> Dict[str, List[Block]]:
    idx: Dict[str, List[Block]] = {}
    for b in rg.walk():
        if b.kind in ("function", "class"):
            idx.setdefault(b.name, []).append(b)
    return idx


def class_info(rg: RepoGraph, name: str) -> List[Dict]:
    """Where class `name` is defined and what methods it actually has -- so a
    runtime `'X' object has no attribute 'y'` can be turned into a targeted fix
    at the DEFINITION site (the file the traceback never names)."""
    out: List[Dict] = []
    for rel, mod in rg.files.items():
        for b in mod.walk():
            if b.kind == "class" and b.name == name:
                methods = [c.name for c in b.children if c.kind == "function"]
                out.append({"file": rel, "line": b.line, "methods": methods})
    return out


def defined_in(rg: RepoGraph, name: str) -> List[Dict]:
    """Where a function/class `name` is defined (file, line)."""
    out: List[Dict] = []
    for rel, mod in rg.files.items():
        for b in mod.walk():
            if b.kind in ("function", "class") and b.name == name:
                out.append({"file": rel, "line": b.line, "kind": b.kind})
    return out


# --------------------------------------------------------------------------- #
# Reference queries  (the blast radius)  -- language-aware, exact tokens
# --------------------------------------------------------------------------- #
@dataclass
class Ref:
    file: str
    line: int
    col: int
    end_line: int
    end_col: int
    byte_start: int
    byte_end: int
    path: str
    kind: str          # call | attr | text
    snippet: str

    def loc(self) -> str:
        return f"{self.file}:{self.line}"


def _ref_from(n: Construct, kind: str) -> Ref:
    return Ref(file=getattr(n, "file", _file_of_path(n.path)), line=n.line,
               col=n.col, end_line=n.end_line, end_col=n.end_col,
               byte_start=n.byte_start, byte_end=n.byte_end, path=n.path,
               kind=kind, snippet=(n.raw or "").strip()[:200])


_MEMBER_DELIMS = (".", "::", "->", "/")
_RANK = {"call": 3, "attr": 2, "text": 1}


def _classify_token(text: str, s: int, e: int) -> Optional[str]:
    """How is the token at [s,e) used: a call, a member access, or a bare ref?"""
    before = text[:s].rstrip()
    after = text[e:].lstrip()
    is_member = any(before.endswith(d) for d in _MEMBER_DELIMS)
    if after[:1] == "(":
        return "call"
    if is_member:
        return "attr"
    return "text"


def find_references(rg: RepoGraph, name: str, *, include_attr: bool = True,
                    max_sites: Optional[int] = None) -> List[Ref]:
    """Every site using `name`, across the repo, one per (file,line), strongest
    kind winning. Exact whole-token match under each construct's own language,
    so suffixes (`?`/`!`) and kebab names are never split. `max_sites` bounds the
    result (None = unbounded); callers cap common names (see fixer expansion)."""
    bare = _bare(name)
    if not bare:
        return []
    best: Dict[Tuple[str, int], Ref] = {}

    def add(n: Construct, kind: str):
        r = _ref_from(n, kind)
        key = (r.file, r.line)
        cur = best.get(key)
        if cur is None or _RANK[kind] > _RANK.get(cur.kind, 0):
            best[key] = r

    for n in rg.flatten():
        lang = getattr(n, "lang", "") or ""
        # direct call / constructor by exact callee
        if n.kind == CALL and _bare(n.callee) == bare:
            add(n, "call")
            continue
        text = n.raw or ""
        for tok, s, e in _tokens(text, lang):
            if tok != bare:
                continue
            kind = _classify_token(text, s, e)
            if kind == "attr" and not include_attr:
                continue
            add(n, kind)
            break
    out = sorted(best.values(), key=lambda r: (r.file, r.line))
    return out[:max_sites] if max_sites else out


def symbol_at(rg: RepoGraph, file: str, line: int) -> List[str]:
    """Best-guess symbol name(s) referenced at file:line, using the same
    language-aware tokenizer (so `empty?`/kebab names come back whole)."""
    names: List[str] = []
    for n in rg.flatten():
        if getattr(n, "file", "") != file:
            continue
        if not (n.line <= line <= (n.end_line or n.line)):
            continue
        lang = getattr(n, "lang", "") or ""
        if n.kind == CALL and n.callee:
            names.append(_bare(n.callee))
        text = n.raw or ""
        for tok, s, e in _tokens(text, lang):
            if _classify_token(text, s, e) in ("attr", "call"):
                names.append(tok)
    seen, uniq = set(), []
    for s in names:
        if s and s not in seen:
            seen.add(s); uniq.append(s)
    return uniq


# --------------------------------------------------------------------------- #
# Call resolution  (fix #2/#4: scope-distance, high-confidence wire breaks only)
# --------------------------------------------------------------------------- #
@dataclass
class ResolveResult:
    resolved: Dict[str, str] = field(default_factory=dict)   # call path -> reason
    unresolved: List[Ref] = field(default_factory=list)      # high-confidence breaks


_BUILTINS = {
    "print", "len", "range", "int", "str", "float", "bool", "list", "dict",
    "set", "tuple", "open", "isinstance", "super", "enumerate", "zip", "map",
    "filter", "sorted", "min", "max", "sum", "abs", "any", "all", "getattr",
    "setattr", "hasattr", "delattr", "format", "repr", "type", "id", "next",
    "iter", "append", "extend", "get", "keys", "values", "items", "join",
    "split", "strip", "encode", "decode", "read", "write", "close", "pop",
    "insert", "remove", "add", "update", "copy", "sort", "reverse", "index",
    "count", "find", "replace", "startswith", "endswith", "lower", "upper",
    "print", "input", "vars", "dir", "callable", "issubclass", "round",
}


def _defs_of(rg: RepoGraph, file: str) -> Set[str]:
    return rg.file_defs.get(file, set())


def _binds_of(rg: RepoGraph, file: str) -> Set[str]:
    """Every name a module EXPORTS: defs/classes, module-level assignments, and
    names it re-imports (a re-export). `from mod import X` is valid against any
    of these, so a mismatch is flagged only when X is in none of them."""
    return (rg.file_binds.get(file, set())
            | rg.imported_names.get(file, set()))


_SIMPLE_NAME = re.compile(r"^[A-Za-z_][\w?!\-]*$")


def resolve_calls(rg: RepoGraph) -> ResolveResult:
    idx = def_index(rg)                 # name -> [blocks]
    # per-file local variable / parameter names: a bare call to one of these is a
    # local callable (a `cls(...)`/`self(...)` constructor, a callback param, a
    # function held in a variable) -- NEVER a wire break.
    file_vars: Dict[str, Set[str]] = {}
    for rel, mod in rg.files.items():
        vs: Set[str] = set()
        for b in mod.walk():
            vs.update(getattr(b, "variables", {}).keys())
        file_vars[rel] = vs
    res = ResolveResult()
    for mod in rg.root.children:
        file = mod.name
        frm = rg.imports_from.get(file, {})          # name -> repo relpath
        heads = rg.module_heads.get(file, {})        # alias -> repo relpath
        imported = rg.imported_names.get(file, set())
        localdefs = _defs_of(rg, file)
        localvars = file_vars.get(file, set())
        for n in mod.flatten():
            if n.kind != CALL:
                continue
            callee = (n.callee or "").strip()
            bare = _bare(callee)
            if not bare:
                continue
            head = callee.replace("::", ".").replace("->", ".").split(".", 1)[0].strip()
            is_dotted = "." in callee or "::" in callee or "->" in callee
            lang = getattr(n, "lang", "") or ""

            # 0) callee is an EXPRESSION, not a plain name -- a subscript or an
            #    inline call result (`CLI_TASKS[action](...)`, `factory()(...)`).
            #    There is no single definition to resolve; the type layer owns it.
            if not _SIMPLE_NAME.match(bare):
                res.resolved[n.path] = "expr-call"
                continue

            # 1) defined right here, or a language builtin -> resolved
            if (bare in localdefs or bare in _BUILTINS
                    or (lang == "python" and bare in _PY_BUILTINS)):
                res.resolved[n.path] = "local/builtin"
                continue

            # 2) `from <repo module> import bare` where the target repo module
            #    does NOT define bare (frm now holds the RESOLVED repo relpath, so
            #    stdlib/third-party imports never reach here). crypto.validate case.
            if bare in frm:
                tgt = frm[bare]
                if tgt in rg.file_binds and bare not in _binds_of(rg, tgt):
                    res.unresolved.append(_ref_from(n, "from-import-mismatch"))
                else:
                    res.resolved[n.path] = "imported"    # matched or a re-export
                continue

            # 3) `mod.bare()` where `mod` is a REPO module IN SCOPE for this file
            #    (bound via a relative/same-package import) that lacks bare. A
            #    stdlib `import json` -> `json.loads()` never matches: json is not
            #    in this file's heads, so it falls through to (4) as a receiver.
            if is_dotted and head in heads:
                tgt = heads[head]
                if tgt in rg.file_binds and bare not in _binds_of(rg, tgt):
                    res.unresolved.append(_ref_from(n, "module-attr-mismatch"))
                else:
                    res.resolved[n.path] = "module-call"
                continue

            # 4) any other dotted call (variable / unknown receiver) -> NOT a
            #    wire break; the type-check layer owns receiver-typed calls
            if is_dotted:
                res.resolved[n.path] = "receiver-call"
                continue

            # 5) bare name that is imported, or a LOCAL variable/parameter
            #    (`cls`, `self`, a callback held in a var) -> resolved, not a break
            if bare in imported or bare in localvars or bare in ("self", "cls"):
                res.resolved[n.path] = "imported/local-var"
                continue

            # 6) bare, not local/builtin/imported/var: flag ONLY if defined
            #    NOWHERE (a genuine dangling name -- save_expense/store_expense).
            #    A name defined somewhere is resolved leniently to avoid alarms.
            defs = idx.get(bare, [])
            if not defs and (bare[:1].isalpha() or bare[:1] == "_"):
                res.unresolved.append(_ref_from(n, "undefined-call"))
            else:
                res.resolved[n.path] = "global"
    return res


# --------------------------------------------------------------------------- #
# Blast radius for the fixer
# --------------------------------------------------------------------------- #
def blast_radius(rg: RepoGraph, name: str, *, max_sites: Optional[int] = None) -> List[Dict]:
    return [{"file": r.file, "line": r.line, "col": r.col,
             "end_line": r.end_line, "end_col": r.end_col,
             "byte_start": r.byte_start, "byte_end": r.byte_end,
             "kind": r.kind, "snippet": r.snippet}
            for r in find_references(rg, name, max_sites=max_sites)]
