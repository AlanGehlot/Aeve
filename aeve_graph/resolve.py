"""
Generic import resolution - Tier 3, with no per-language code.

An import is resolved by matching its module string against the paths of files
already in the index, then VERIFYING the candidate with the graph itself: the
file must actually contain a node with the imported name. That containment
check is what collapses the ambiguity, and it works identically in every
language because it uses our own CONTAINS data rather than language semantics.

Per-language input is limited to conventions.json (index filenames, extensions).
"""
import os, re, json

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "conventions.json")) as f:
    CONVENTIONS = {k: v for k, v in json.load(f).items() if not k.startswith("_")}

# universal separators: dots, slashes, back-slashes, double colons, angle/quote noise
SEP = re.compile(r"[./\\]+|::")
STRIP = ' "\'<>'


def tokenize(module: str):
    """'..core.base' -> ['core','base']   'a::b::c' -> ['a','b','c']"""
    m = module.strip(STRIP)
    parts = [p for p in SEP.split(m) if p]
    return parts


def is_relative(module: str) -> bool:
    m = module.strip(STRIP)
    return m.startswith(".") or m.startswith("/")


def path_segments(path: str, root: str, lang: str):
    rel = os.path.relpath(path, root).replace("\\", "/")
    rel = re.sub(r"\.[A-Za-z0-9_]+$", "", rel)          # drop extension
    segs = [s for s in rel.split("/") if s and s != "."]
    idx = CONVENTIONS.get(lang, {}).get("index_names", [])
    if segs and segs[-1] in idx:                         # foo/index.ts == foo
        segs = segs[:-1]
    return segs


def suffix_score(file_segs, imp_segs):
    """How many trailing segments agree."""
    n = 0
    for a, b in zip(reversed(file_segs), reversed(imp_segs)):
        if a != b:
            break
        n += 1
    return n


class ImportResolver:
    def __init__(self, store, root):
        self.store = store
        self.root = os.path.abspath(root)
        self.files = []          # (path, lang, file_segs, dir_segs)
        for path, lang in store.all_files():
            fsegs = path_segments(path, self.root, lang)
            dsegs = path_segments(os.path.dirname(path) + "/_", self.root, lang)[:-1] \
                    if os.path.dirname(path) else []
            self.files.append((path, lang, fsegs, dsegs))
        # name -> set(paths) that define it, straight from the node table
        self.defines = {}
        for path, lang in store.all_files():
            for nid, name, qname, kind, parent in store.nodes_in(path):
                self.defines.setdefault(name, set()).add(path)

    def resolve(self, module, imported_name=None, importer=None, lang=None):
        """
        -> (path, confidence, reason) or (None, 0.0, reason)
        confidence 1.0 = unique suffix match verified by containment
        """
        imp_segs = tokenize(module)
        if not imp_segs:
            return None, 0.0, "empty module string"

        # match against the FILE path and against its containing directory.
        # Go/Java-style imports name a package directory; JS/Python name a file.
        # Scoring both, and preferring the stronger, covers each without a
        # language branch.
        scored = []
        for path, flang, fsegs, dsegs in self.files:
            if lang and flang != lang:
                continue
            sf = suffix_score(fsegs, imp_segs)
            sd = suffix_score(dsegs, imp_segs)
            s = max(sf, sd)
            if s:
                scored.append((s, path, sd > sf))
        if not scored:
            return None, 0.0, "no path suffix match (likely external/stdlib)"

        best = max(s for s, _, _ in scored)
        # A file-path match is stronger evidence than a directory match at the
        # same depth: JS/Python name a file, Go/Java name a package. Prefer the
        # file interpretation, fall back to the package one.
        file_cands = [p for s, p, isdir in scored if s == best and not isdir]
        dir_cands  = [p for s, p, isdir in scored if s == best and isdir]
        cands = file_cands or dir_cands
        pkg_level = not file_cands

        # A package-level hit that spans several files in one directory is a
        # package import (Go, Java wildcard). Report the directory.
        if pkg_level and len(cands) > 1 and not imported_name:
            dirs = {os.path.dirname(p) for p in cands}
            if len(dirs) == 1:
                return dirs.pop(), 0.8, f"package directory (suffix {best}, {len(cands)} files)"

        # --- graph verification: the file must define the imported name ---
        if imported_name and len(cands) > 1:
            owners = self.defines.get(imported_name, set())
            verified = [p for p in cands if p in owners]
            if len(verified) == 1:
                return verified[0], 1.0, f"suffix {best} + defines '{imported_name}'"
            if verified:
                cands = verified

        # --- proximity tie-break for relative imports ---
        if len(cands) > 1 and importer and is_relative(module):
            base = os.path.dirname(os.path.abspath(importer))
            cands.sort(key=lambda p: len(os.path.relpath(p, base).split(os.sep)))
            return cands[0], 0.7, f"suffix {best} + nearest to importer"

        if len(cands) == 1:
            if imported_name and cands[0] in self.defines.get(imported_name, set()):
                return cands[0], 1.0, f"suffix {best} + defines '{imported_name}'"
            return cands[0], 0.9, f"unique suffix match ({best} segments)"

        return cands[0], 0.4, f"ambiguous: {len(cands)} candidates at suffix {best}"

    def resolve_inherit(self, base_name, importer_path):
        """Base class -> node id. Prefers a class this file actually imports."""
        base_short = base_name.split(".")[-1].split("::")[-1]
        hits = self.store.find_by_name(base_short)
        if not hits:
            return None, 0.0, "base not found in repo (external)"
        if len(hits) == 1:
            return hits[0][0], 1.0, "unique definition"
        same = [h for h in hits if h[1] == importer_path]
        if len(same) == 1:
            return same[0][0], 0.9, "defined in same file"
        return hits[0][0], 0.3, f"ambiguous: {len(hits)} definitions"
