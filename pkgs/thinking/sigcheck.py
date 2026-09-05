"""
Static cross-file SIGNATURE consistency check for DAG builds.

The cross-file verifier proves a symbol EXISTS; it does not check that a call
MATCHES the symbol's shape. That is the recurring failure of independently
generated files: worker A defines `class Commit(tree_sha, parent_sha, ...)`,
worker B calls `Commit(tree=..., parent=...)`. The class exists, every module
imports, the program even launches (an argparse CLI exits clean with no args) --
and then `commit` crashes with `unexpected keyword 'tree'`. Same shape as the
chess `Board.setup_from_layout()` called with no argument.

This is the "manager" that holds every worker's real interface and checks, with
ZERO model tokens and no execution, that each cross-file call fits the callee's
actual signature:

  * a keyword argument that is not one of the callee's parameters
    (and the callee has no **kwargs)                  -> `unexpected keyword`
  * a required positional parameter left unfilled
    (and the callee has no *args)                     -> `missing argument`

It resolves three call shapes: a direct constructor `Cls(...)`, a direct
function `fn(...)`, and a method on a locally- or self-constructed object
(`x = Cls(); x.m(...)` / `self.x = Cls(); self.x.m(...)`). Everything it cannot
resolve confidently -- a callee it can't find, `*args`/`**kwargs` on the callee,
a decorated function, `*a`/`**kw` unpacking at the call site -- is SKIPPED, never
flagged, so it cannot false-fail a working build.
"""
from __future__ import annotations

import ast
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


def _render_sig(name: str, sig: "_Sig") -> str:
    parts = []
    for pname, has_def, kw_only in sig.params:
        parts.append(f"{pname}=..." if has_def else pname)
    if sig.varargs:
        parts.append("*args")
    if sig.kwargs:
        parts.append("**kwargs")
    return f"{name}({', '.join(parts)})"


def contract(path: str) -> str:
    """A precise public-interface contract for a file: the EXACT call signature
    of every public function and class (constructor params + public methods).
    This is what a downstream worker needs to call the file correctly -- the
    field/parameter names an outline omits (e.g. `Commit(tree_sha, parent_sha,
    ...)` so a caller does not invent `Commit(tree=...)`)."""
    tree = _parse(path)
    if tree is None:
        return ""
    lines: List[str] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("_"):
                continue
            sig = _func_sig(node, drop_first=False)
            if sig.ok:
                lines.append("def " + _render_sig(node.name, sig))
        elif isinstance(node, ast.ClassDef):
            ctor, methods = _class_ctor(node)
            lines.append("class " + _render_sig(node.name, ctor)
                         if ctor.ok else f"class {node.name}(...)")
            for m, msig in methods.items():
                if m.startswith("_") or not msig.ok:
                    continue
                lines.append("    def " + _render_sig(m, msig))
    return "\n".join(lines)


@dataclass
class SigBreak:
    file: str
    line: int
    message: str

    def render(self) -> str:
        loc = f"{self.file}:{self.line}" if self.line else self.file
        return f"{loc}  [signature]  {self.message}"


@dataclass
class _Sig:
    params: List[Tuple[str, bool, bool]] = field(default_factory=list)  # (name, has_default, kw_only)
    varargs: bool = False        # def f(*args)
    kwargs: bool = False         # def f(**kw)
    ok: bool = True              # False => don't check against this (decorated, unknown)

    @property
    def names(self):
        return {p[0] for p in self.params}


# --------------------------------------------------------------------------- #
# Signature extraction
# --------------------------------------------------------------------------- #
_SAFE_DECORATORS = {"staticmethod", "classmethod", "property", "dataclass",
                    "abstractmethod", "final", "override"}


def _deco_name(d) -> str:
    if isinstance(d, ast.Name):
        return d.id
    if isinstance(d, ast.Attribute):
        return d.attr
    if isinstance(d, ast.Call):
        return _deco_name(d.func)
    return ""


def _sig_from_arguments(a: ast.arguments, drop_first: bool) -> _Sig:
    pos = list(a.posonlyargs) + list(a.args)
    if drop_first and pos:
        pos = pos[1:]                                   # strip self / cls
    ndef = len(a.defaults)
    params: List[Tuple[str, bool, bool]] = []
    for i, arg in enumerate(pos):
        has_def = i >= (len(pos) - ndef)
        params.append((arg.arg, has_def, False))
    for i, arg in enumerate(a.kwonlyargs):
        has_def = a.kw_defaults[i] is not None
        params.append((arg.arg, has_def, True))
    return _Sig(params=params, varargs=a.vararg is not None,
                kwargs=a.kwarg is not None)


def _func_sig(node, drop_first: bool) -> _Sig:
    # a decorator we don't understand may rewrite the signature -> don't trust it
    for d in node.decorator_list:
        if _deco_name(d) not in _SAFE_DECORATORS:
            return _Sig(ok=False)
    return _sig_from_arguments(node.args, drop_first)


def _class_ctor(node: ast.ClassDef):
    """Return (ctor_sig, {method_name: sig}) for a class."""
    methods: Dict[str, _Sig] = {}
    init = None
    fields: List[Tuple[str, bool, bool]] = []
    is_dataclass = any(_deco_name(d) == "dataclass" for d in node.decorator_list)
    for b in node.body:
        if isinstance(b, (ast.FunctionDef, ast.AsyncFunctionDef)):
            methods[b.name] = _func_sig(b, drop_first=True)
            if b.name == "__init__":
                init = methods[b.name]
        elif isinstance(b, ast.AnnAssign) and isinstance(b.target, ast.Name):
            # dataclass field (a class-level annotated name)
            fields.append((b.target.id, b.value is not None, False))
    if init is not None and init.ok and init.params:
        ctor = init
    elif is_dataclass or (fields and init is None):
        ctor = _Sig(params=fields)
    elif init is not None:
        ctor = init
    else:
        ctor = _Sig(ok=False)          # unknown constructor -> don't check
    return ctor, methods


@dataclass
class _ModuleAPI:
    funcs: Dict[str, _Sig] = field(default_factory=dict)
    classes: Dict[str, Tuple[_Sig, Dict[str, _Sig]]] = field(default_factory=dict)


def _module_api(tree: ast.Module) -> _ModuleAPI:
    api = _ModuleAPI()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            api.funcs[node.name] = _func_sig(node, drop_first=False)
        elif isinstance(node, ast.ClassDef):
            api.classes[node.name] = _class_ctor(node)
    return api


# --------------------------------------------------------------------------- #
# Import resolution  (local name -> (target module api, target symbol name))
# --------------------------------------------------------------------------- #
def _candidates(base_dir: str, parts: List[str]) -> List[str]:
    stem = os.path.join(base_dir, *parts)
    return [stem + ".py", os.path.join(stem, "__init__.py")]


def _resolve_import_file(importing_file: str, module: Optional[str], level: int,
                         root: str) -> Optional[str]:
    parts = module.split(".") if module else []
    bases = []
    if level > 0:
        pkg = os.path.dirname(os.path.abspath(importing_file))
        for _ in range(level - 1):
            pkg = os.path.dirname(pkg)
        bases.append(pkg)
    else:
        bases.append(os.path.dirname(os.path.abspath(importing_file)))
        bases.append(os.path.abspath(root))
    for base in bases:
        for cand in (_candidates(base, parts) if parts else []):
            if os.path.isfile(cand):
                return os.path.abspath(cand)
    return None


# --------------------------------------------------------------------------- #
# Call checking
# --------------------------------------------------------------------------- #
def _check_call(call: ast.Call, sig: _Sig) -> Optional[str]:
    if not sig.ok:
        return None
    # unpacking at the call site -> we can't count args reliably
    if any(isinstance(a, ast.Starred) for a in call.args):
        return None
    kw_names = []
    for k in call.keywords:
        if k.arg is None:            # **kwargs unpack -> unknown keywords
            return None
        kw_names.append(k.arg)
    n_pos = len(call.args)

    # 1) unexpected keyword
    if not sig.kwargs:
        for kw in kw_names:
            if kw not in sig.names:
                have = ", ".join(p[0] for p in sig.params) or "no parameters"
                return f"passes keyword `{kw}` but the definition takes ({have})"

    # 2) missing required positional/keyword-only argument
    if not sig.varargs:
        filled = set(kw_names)
        pos_params = [p for p in sig.params if not p[2]]      # not kw-only
        for idx, (name, has_def, _kw) in enumerate(pos_params):
            if idx < n_pos:
                continue                                      # filled by position
            if name in filled:
                continue
            if not has_def:
                return (f"is missing required argument `{name}` "
                        f"(definition takes {len(pos_params)} positional)")
    for (name, has_def, kw_only) in sig.params:
        if kw_only and not has_def and name not in kw_names:
            return f"is missing required keyword argument `{name}`"
    return None


class _FileChecker(ast.NodeVisitor):
    """Walks one file, resolving constructor/function/method calls to signatures
    in the registry and checking each. Tracks simple `x = Cls()` / `self.x =
    Cls()` bindings per function scope for method-call resolution."""

    def __init__(self, rel: str, local: _ModuleAPI,
                 imports: Dict[str, Tuple[_ModuleAPI, str]]):
        self.rel = rel
        self.local = local
        self.imports = imports          # name -> (module api, symbol name)
        self.breaks: List[SigBreak] = []
        self._scopes: List[Dict[str, str]] = [{}]   # var/self.attr -> class name

    # -- helpers ---------------------------------------------------------- #
    def _class_of_name(self, name: str):
        """(ctor_sig, methods) for a class referred to by `name`, or None."""
        if name in self.local.classes:
            return self.local.classes[name]
        if name in self.imports:
            api, sym = self.imports[name]
            if sym in api.classes:
                return api.classes[sym]
        return None

    def _func_of_name(self, name: str) -> Optional[_Sig]:
        if name in self.local.funcs:
            return self.local.funcs[name]
        if name in self.imports:
            api, sym = self.imports[name]
            if sym in api.funcs:
                return api.funcs[sym]
        return None

    def _bind(self, key: str, value):
        # value: ast node of an assignment RHS; record class if it's Cls(...)
        if isinstance(value, ast.Call):
            f = value.func
            cname = f.id if isinstance(f, ast.Name) else None
            if cname and self._class_of_name(cname) is not None:
                self._scopes[-1][key] = cname

    def _lookup_var_class(self, key: str) -> Optional[str]:
        for sc in reversed(self._scopes):
            if key in sc:
                return sc[key]
        return None

    # -- scope tracking --------------------------------------------------- #
    def visit_FunctionDef(self, node):
        self._scopes.append({})
        self.generic_visit(node)
        self._scopes.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Assign(self, node):
        for tgt in node.targets:
            if isinstance(tgt, ast.Name):
                self._bind(tgt.id, node.value)
            elif (isinstance(tgt, ast.Attribute)
                  and isinstance(tgt.value, ast.Name) and tgt.value.id == "self"):
                self._bind("self." + tgt.attr, node.value)
        self.generic_visit(node)

    # -- the check --------------------------------------------------------- #
    def visit_Call(self, node):
        f = node.func
        sig = None
        label = ""
        if isinstance(f, ast.Name):
            cls = self._class_of_name(f.id)
            if cls is not None:
                sig, label = cls[0], f"`{f.id}(...)`"
            else:
                fn = self._func_of_name(f.id)
                if fn is not None:
                    sig, label = fn, f"`{f.id}(...)`"
        elif isinstance(f, ast.Attribute):
            key = None
            if isinstance(f.value, ast.Name):
                key = f.value.id
            elif (isinstance(f.value, ast.Attribute)
                  and isinstance(f.value.value, ast.Name)
                  and f.value.value.id == "self"):
                key = "self." + f.value.attr
            if key:
                cname = self._lookup_var_class(key)
                if cname:
                    cls = self._class_of_name(cname)
                    if cls is not None and f.attr in cls[1]:
                        sig, label = cls[1][f.attr], f"`{cname}.{f.attr}(...)`"
        if sig is not None:
            msg = _check_call(node, sig)
            if msg:
                self.breaks.append(SigBreak(
                    self.rel, getattr(node, "lineno", 0), f"{label} {msg}"))
        self.generic_visit(node)


# --------------------------------------------------------------------------- #
# Public entry
# --------------------------------------------------------------------------- #
@dataclass
class SigResult:
    ok: bool
    breaks: List[SigBreak] = field(default_factory=list)
    checked: List[str] = field(default_factory=list)

    def summary(self) -> str:
        return ("signatures consistent" if self.ok
                else f"{len(self.breaks)} signature mismatch(es)")

    def feedback(self) -> str:
        lines = ["A call does not match the definition's signature. Fix ONLY "
                 "these -- rename the argument or add the missing one to match "
                 "the definition; do not touch anything else:"]
        for b in self.breaks:
            lines.append(f"  - {b.render()}")
        return "\n".join(lines)


def _parse(path: str) -> Optional[ast.Module]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return ast.parse(fh.read())
    except Exception:
        return None


def check(files: List[str], root: str) -> SigResult:
    root = os.path.abspath(root)
    written = []
    for f in files:
        p = os.path.abspath(f if os.path.isabs(f) else os.path.join(root, f))
        if p.endswith(".py") and os.path.isfile(p):
            written.append(p)

    api_cache: Dict[str, Optional[_ModuleAPI]] = {}

    def api_for(path: str) -> Optional[_ModuleAPI]:
        path = os.path.abspath(path)
        if path in api_cache:
            return api_cache[path]
        tree = _parse(path)
        api = _module_api(tree) if tree is not None else None
        api_cache[path] = api
        return api

    breaks: List[SigBreak] = []
    checked: List[str] = []
    for path in written:
        tree = _parse(path)
        if tree is None:
            continue
        local = _module_api(tree)
        api_cache[os.path.abspath(path)] = local
        # build import map for this file
        imports: Dict[str, Tuple[_ModuleAPI, str]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                tgt = _resolve_import_file(path, node.module, node.level or 0, root)
                if not tgt:
                    continue
                tapi = api_for(tgt)
                if tapi is None:
                    continue
                for a in node.names:
                    if a.name == "*":
                        continue
                    imports[a.asname or a.name] = (tapi, a.name)
        rel = os.path.relpath(path, root)
        chk = _FileChecker(rel, local, imports)
        chk.visit(tree)
        breaks.extend(chk.breaks)
        checked.append(rel)

    return SigResult(ok=not breaks, breaks=breaks, checked=checked)
