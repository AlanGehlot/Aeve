"""
Blast-radius bridge: the universal STRUCTURAL layer, wired to the fixer.

The dual gate (batch type-check + ast) tells us WHAT is broken and WHERE the
checker happened to trip. This layer, built on `aeve_flow.repo_graph` (the repo
root over the touched Block graph), adds the two things a per-file checker can't:

  1. WIRE-BREAK detection for every language -- an unresolved project call
     (worker A imported `save_expense`, worker B named it `store_expense`) that a
     missing/weak toolchain would never have flagged. This is the structural
     gate's contribution where the semantic gate is silent.

  2. BLAST-RADIUS expansion -- given any error site, find EVERY other site that
     uses the same symbol across the repo, so the fixer reconciles the whole seam
     in ONE pass instead of tripping the gate once per caller. This is the
     "manager sees the overlap and fixes it all at once" behaviour.

Everything here is best-effort and guarded: any failure returns the errors
unchanged, so the layer only ever ADDS signal -- it never breaks a build.
"""
from __future__ import annotations

import difflib
import os
import re
from typing import Dict, List, Optional, Tuple

try:
    from aeve_flow import repo_graph as _rg
except Exception:                       # aeve_flow absent -> layer no-ops
    _rg = None

# Runtime tracebacks the structural graph can localise to a DEFINITION site.
_ATTR_RE = re.compile(r"'(\w+)' object has no attribute '(\w+)'")
_NAME_RE = re.compile(r"name '(\w+)' is not defined")
_IMPORT_RE = re.compile(r"cannot import name '(\w+)' from '([\w.]+)'")


def _rel(p: str, root: str) -> str:
    try:
        return os.path.relpath(p, root)
    except Exception:
        return p


def _read_sources(paths: List[str], root: str) -> Dict[str, str]:
    files: Dict[str, str] = {}
    for p in paths:
        ap = p if os.path.isabs(p) else os.path.join(root, p)
        if not os.path.isfile(ap):
            continue
        if _rg is None or not _rg.lang_of(ap):
            continue
        try:
            with open(ap, "r", encoding="utf-8", errors="replace") as f:
                files[_rel(ap, root)] = f.read()
        except Exception:
            continue
    return files


def build_graph(paths: List[str], root: str):
    """Build the repo graph over the touched files, or None if unavailable."""
    if _rg is None:
        return None
    files = _read_sources(paths, root)
    if not files:
        return None
    try:
        return _rg.build_repo(files)
    except Exception:
        return None


def wire_breaks(graph, vouched: Optional[set] = None) -> List[Dict]:
    """Unresolved project-looking calls -> error dicts, multi-language.

    COMPILER VETO (#4): a file the real type-checker already passed
    (`vouched`) is trusted -- its structural wire-breaks are suppressed, so an
    external import or a framework global the name-level pass can't see never
    becomes a false positive that deadlocks `static_ok`."""
    if graph is None or _rg is None:
        return []
    try:
        res = _rg.resolve_calls(graph)
    except Exception:
        return []
    vouched = vouched or set()
    out = []
    for r in res.unresolved:
        if r.file in vouched:                 # type-checker already vouched clean
            continue
        out.append({"file": r.file, "line": r.line,
                    "message": (f"call `{r.snippet}` resolves to no definition in "
                                f"the repo -- a name mismatch across files "
                                f"(check the seam / import).")})
    return out


# Ultra-common identifiers whose global blast radius is meaningless noise. An
# unqualified match on one of these is confined to the error's OWN file, never
# expanded repo-wide (fix #1).
_STOPLIST = {
    "id", "ids", "get", "set", "put", "post", "delete", "update", "data",
    "name", "value", "val", "key", "keys", "item", "items", "handle", "run",
    "main", "init", "call", "apply", "process", "to_dict", "from_dict",
    "to_json", "from_json", "load", "save", "read", "write", "open", "close",
    "next", "add", "remove", "find", "index", "start", "stop", "reset",
    "clear", "copy", "new", "create", "build", "make", "parse", "format",
    "send", "recv", "emit", "render", "draw", "print", "log", "error",
    "result", "response", "request", "self", "this", "args", "kwargs",
}

# Per-symbol cardinality cap: more matches than this and the name is treated as
# too common to expand globally (fix #1).
_MAX_EXPAND = 8


def expand(graph, errors: List[Dict], *, cap: int = 40
           ) -> Tuple[List[Dict], List[Dict], List[str]]:
    """For each error, add the OTHER sites that use the same symbol, so the fixer
    fixes the whole seam at once -- but NEVER for a symbol so common the expansion
    would flood the fixer with unrelated files (fix #1):

      * > _MAX_EXPAND matches, or a stop-list name used without a qualifier
        -> confine expansion to the error's OWN file (or skip if still trivial).

    Returns (all_errors, added, skipped) -- `skipped` names the symbols whose
    global expansion was deliberately suppressed, so it is logged, never silent."""
    if graph is None or _rg is None or not errors:
        return errors, [], []
    have = {(e.get("file"), e.get("line")) for e in errors}
    added: List[Dict] = []
    skipped: List[str] = []
    seen_syms: set = set()
    for e in errors:
        f, ln = e.get("file"), e.get("line")
        if not f or not ln:
            continue
        try:
            syms = _rg.symbol_at(graph, f, int(ln))
        except Exception:
            continue
        for sym in syms:
            if not sym or sym in seen_syms:
                continue
            seen_syms.add(sym)
            try:
                refs = _rg.find_references(graph, sym)
            except Exception:
                continue
            if len(refs) < 2:            # only a real multi-site seam is worth it
                continue
            # --- cardinality cap / stop-list (fix #1) ---
            common = sym.lower() in _STOPLIST
            if len(refs) > _MAX_EXPAND or common:
                same = [r for r in refs if r.file == f]
                if len(same) < 2:        # nothing local to reconcile -> skip
                    skipped.append(f"{sym}({len(refs)})")
                    continue
                refs = same              # confine to the error's own file
                skipped.append(f"{sym}(global {len(refs)}->file)")
            for r in refs:
                key = (r.file, r.line)
                if key in have:
                    continue
                have.add(key)
                site = {"file": r.file, "line": r.line,
                        "message": (f"same seam as the error above: this site also "
                                    f"uses `{sym}`. Verify it matches the one "
                                    f"canonical definition; leave it UNCHANGED if it "
                                    f"already does -- do not edit correct code.")}
                added.append(site)
                if len(added) >= cap:
                    break
    return errors + added, added, skipped


def relative_import_breaks(touched_paths: List[str], root: str) -> List[Dict]:
    """Catch a Python relative import that reaches ABOVE the top-level package
    (`from ..math import X` in a module only one package deep) -- a guaranteed
    `ImportError: attempted relative import beyond top-level package` that breaks
    the whole build at import, but which a per-file parse/type check never sees
    because each file is syntactically fine on its own. Deterministic, $0."""
    import ast as _ast
    out: List[Dict] = []
    for p in touched_paths:
        ap = p if os.path.isabs(p) else os.path.join(root, p)
        if not ap.endswith(".py") or not os.path.isfile(ap):
            continue
        try:
            rel = os.path.relpath(ap, root).replace("\\", "/")
        except Exception:
            rel = os.path.basename(ap)
        depth = rel.count("/")            # package levels above the file
        try:
            with open(ap, "r", encoding="utf-8", errors="replace") as f:
                tree = _ast.parse(f.read())
        except Exception:
            continue
        for node in _ast.walk(tree):
            if isinstance(node, _ast.ImportFrom) and node.level and node.level > depth:
                mod = ("." * node.level) + (node.module or "")
                fix = ("." * max(1, depth)) + (node.module or "")
                out.append({"file": rel, "line": node.lineno,
                            "message": (f"relative import `from {mod} import ...` "
                                        f"reaches ABOVE the top-level package "
                                        f"(this file is only {depth} package "
                                        f"level(s) deep) -> ImportError at launch. "
                                        f"Use fewer dots: `from {fix} import ...` "
                                        f"or an absolute import.")})
    return out


def enrich_runtime_error(touched_paths: List[str], root: str, report: str,
                         errs: List[Dict]) -> List[Dict]:
    """Turn a runtime traceback into a fix at the DEFINITION site.

    `parse_traceback` gives the fixer the CALL site (e.g. `physics.py:57`, where
    `collider.update_from_transform(...)` blew up). But the fix usually belongs at
    the DEFINITION -- `Collider` in `collider.py`, which lacks that method and the
    traceback never names. This adds an error entry pointing there, listing the
    class's real methods and the closest existing name, so a weak model can act
    instead of flailing no-op edits on the call site. This is the structural
    graph applied to the RUNTIME tier. Best-effort; returns `errs` unchanged on
    any problem."""
    if _rg is None or not report:
        return errs
    graph = build_graph(touched_paths, root)
    if graph is None:
        return errs
    have = {(e.get("file"), e.get("line")) for e in errs}
    extra: List[Dict] = []

    def add(file, line, msg):
        if (file, line) not in have:
            have.add((file, line))
            extra.append({"file": file, "line": line, "message": msg})

    try:
        # 'X' object has no attribute 'y'  -> add/rename method y on class X
        for m in _ATTR_RE.finditer(report):
            cls, attr = m.group(1), m.group(2)
            for info in _rg.class_info(graph, cls):
                methods = info["methods"]
                close = difflib.get_close_matches(attr, methods, n=1)
                msg = (f"class `{cls}` (defined here) has NO attribute/method "
                       f"`{attr}`, but it is used elsewhere. `{cls}`'s real "
                       f"methods are: {', '.join(methods) or '(none)'}. Fix the "
                       f"SEAM: either ADD `{attr}` to `{cls}` here, or change the "
                       f"caller to the correct existing method"
                       + (f" (closest: `{close[0]}`)." if close else "."))
                add(info["file"], info["line"], msg)
        # cannot import name 'X' from 'mod' -> mod's real exports
        for m in _IMPORT_RE.finditer(report):
            nm, mod = m.group(1), m.group(2).split(".")[-1]
            tgt = graph.module_files.get(mod)
            if tgt:
                defs = sorted(graph.file_defs.get(tgt, set()))
                close = difflib.get_close_matches(nm, defs, n=1)
                add(tgt, 1, (f"`{mod}` does not define `{nm}` (an importer expects "
                             f"it). It defines: {', '.join(defs) or '(none)'}. Add "
                             f"`{nm}` here or fix the import"
                             + (f" (closest: `{close[0]}`)." if close else ".")))
        # name 'X' is not defined -> if X exists elsewhere, it's a missing import
        for m in _NAME_RE.finditer(report):
            nm = m.group(1)
            for d in _rg.defined_in(graph, nm):
                add(d["file"], d["line"],
                    f"`{nm}` IS defined here ({d['kind']}) but a caller used it "
                    f"undefined -- the caller is missing an import of `{nm}`.")
    except Exception:
        return errs
    return errs + extra


def enrich(touched_paths: List[str], root: str, errors: List[Dict],
           vouched: Optional[set] = None) -> Tuple[List[Dict], str]:
    """One call for core.py. Builds the graph, adds wire-breaks (vetoed by the
    type-checker's vouched files), expands the combined set to the blast radius
    with the cardinality cap. Returns (errors, note); on any problem returns the
    original errors and an empty note."""
    if _rg is None:
        return errors, ""
    graph = build_graph(touched_paths, root)
    if graph is None:
        return errors, ""
    combined = list(errors)
    wb = wire_breaks(graph, vouched=vouched)
    have = {(e.get("file"), e.get("line")) for e in combined}
    new_wb = [e for e in wb if (e["file"], e["line"]) not in have]
    combined += new_wb
    combined, added, skipped = expand(graph, combined)
    note = (f"structural layer: +{len(new_wb)} wire-break(s), "
            f"+{len(added)} blast-radius site(s)"
            + (f", {len(skipped)} over-common skipped" if skipped else ""))
    return combined, note
