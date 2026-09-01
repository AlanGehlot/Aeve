"""
Language-agnostic extraction.

Everything language-specific lives in queries/<lang>-tags.scm (nodes) and
queries/<lang>-relations.scm (imports/inheritance). No tree-sitter node type
name appears in this file - if one ever does, the design has broken.
"""
import os, hashlib, json
import tree_sitter
from tree_sitter_language_pack import get_parser, get_language
from memory.logger import get_logger

logger = get_logger(__name__)

HERE = os.path.dirname(os.path.abspath(__file__))
QDIR = os.path.join(HERE, "queries")
ANCHOR_QDIR = os.path.join(os.path.dirname(HERE), "aeve_anchor", "queries")
BATCH = 50

with open(os.path.join(HERE, "conventions.json")) as f:
    CONVENTIONS = {k: v for k, v in json.load(f).items() if not k.startswith("_")}

EXT2LANG = {}
for lang, conv in CONVENTIONS.items():
    for e in conv["exts"]:
        EXT2LANG.setdefault(e, lang)


def lang_of(path):
    for e in sorted(EXT2LANG, key=len, reverse=True):
        if path.endswith(e):
            return EXT2LANG[e]
    return None


def _read_query(lang, suffix, dirs):
    for d in dirs:
        p = os.path.join(d, f"{lang}-{suffix}.scm")
        if os.path.exists(p):
            return open(p, encoding="utf-8").read()
    return None


class GraphQueryError(Exception):
    """A required query file is missing or will not compile."""


class GraphParseError(Exception):
    """tree-sitter could not produce a tree for this file.

    Distinct from `extract_file` returning None (which means "no language is
    registered for this path"): the two were indistinguishable to the caller,
    so a broken file was skipped exactly like an irrelevant one - unrecorded,
    and therefore re-read and re-parsed into the same exception on every build.
    """


#: languages we found registered (lang_of) but whose REQUIRED symbol query
#: (tags) is absent - so their files index with zero symbols. Surfaced by
#: build() in stats instead of failing silently, which is the whole E7 bug:
#: 12 of 13 advertised languages had no tags.scm and nobody was told.
MISSING_SYMBOL_QUERIES: set = set()

#: languages whose OPTIONAL relations query is absent - they index symbols and
#: then contribute nothing to the graph: no IMPORTS, no INHERITS, so every one
#: of their symbols sits at the PageRank floor and never surfaces in repo-map.
#: About half the supported languages are in here, and the only notification
#: was a logger.warning nobody reads; build() now reports it as health.
MISSING_RELATION_QUERIES: set = set()

#: Set True to turn a missing/broken required query into a hard exception
#: (correct for CI and packaging checks). Left False at runtime so one
#: unsupported file in a mixed repo does not abort the whole index.
STRICT_QUERIES = False


_QCACHE = {}
def _query(lang, suffix, required=False):
    """Compile the <lang>-<suffix>.scm query.

    `tags` (symbols) is REQUIRED: a registered language with no tags query is a
    packaging error, not "a file with no symbols", and must not pass silently.
    `relations` is optional - plenty of languages have no import/inheritance
    model we capture.
    """
    key = (lang, suffix)
    if key in _QCACHE:
        cached = _QCACHE[key]
        if isinstance(cached, GraphQueryError):
            if required and STRICT_QUERIES:
                raise cached
            return None
        return cached
    dirs = [QDIR, ANCHOR_QDIR]
    text = _read_query(lang, suffix, dirs)
    q = None
    err = None
    if text:
        try:
            q = tree_sitter.Query(get_language(lang), text)
        except Exception as e:
            err = GraphQueryError(f"{lang}-{suffix}.scm failed to compile: {e}")
    elif required:
        err = GraphQueryError(
            f"required query {lang}-{suffix}.scm is missing from {dirs}; "
            f"files of language '{lang}' will have NO symbols")
    else:
        # A MISSING optional query used to set no error at all, so it fell straight
        # past the reporting block below and cached a bare None: the "at most a
        # logger.warning" for an edge-less language only ever fired when a relations
        # query EXISTED and failed to compile. For the ~half of supported languages
        # that simply have no relations.scm, nothing was logged, counted or recorded
        # anywhere - which is precisely why nobody knew they had no edges.
        err = GraphQueryError(
            f"optional query {lang}-{suffix}.scm is missing from {dirs}; "
            f"files of language '{lang}' contribute no {suffix} to the graph")
    if err is not None:
        _QCACHE[key] = err
        if required:
            MISSING_SYMBOL_QUERIES.add(lang)
            logger.error(str(err))
            if STRICT_QUERIES:
                raise err
        else:
            if suffix == "relations":
                MISSING_RELATION_QUERIES.add(lang)
            logger.warning(str(err))
        return None
    _QCACHE[key] = q
    return q


def query_gaps(lang):
    """-> ['symbols'] / ['relations'] / both / [] for `lang`, from the queries the
    compiler actually reached. Only meaningful after a file of that language has been
    extracted, which is why build() persists the answer instead of recomputing it: an
    incremental build parses nothing and would otherwise report a clean bill of health."""
    out = []
    if lang in MISSING_SYMBOL_QUERIES:
        out.append("symbols")
    if lang in MISSING_RELATION_QUERIES:
        out.append("relations")
    return out


def _captures(query, root):
    """-> {capture_name: [nodes]} merged across matches."""
    out = {}
    if query is None:
        return out
    for _, cd in tree_sitter.QueryCursor(query).matches(root):
        for name, nodes in cd.items():
            out.setdefault(name, []).extend(nodes)
    return out


def _matches(query, root):
    """-> [ {capture_name: [nodes]} ] one dict per match, so pairs stay together."""
    if query is None:
        return []
    return [cd for _, cd in tree_sitter.QueryCursor(query).matches(root)]


def extract_file(path, source=None):
    """Returns (lang, hash, nlines, nodes, relations) for one file, None if no language
    is registered for `path`, and raises GraphParseError if the parser rejects it.

    `source` may be the file's raw BYTES or already-decoded text. Pass BYTES whenever
    you have them: the returned hash is then the hash of the file itself, which is what
    an incremental caller compares against on the next build. Decoding first and passing
    the str re-encodes U+FFFD over every byte that was not valid UTF-8, so the hash
    identifies the *repaired* text and can never equal the hash of the bytes on disk -
    which is exactly why non-UTF-8 files used to miss the cache and re-parse forever.
    """
    lang = lang_of(path)
    if lang is None:
        return None
    if source is None:
        with open(path, "rb") as f:
            source = f.read()
    if isinstance(source, bytes):
        src_bytes = source
        # Parse the ORIGINAL bytes; tree-sitter reports byte offsets and txt() slices
        # src_bytes, so a mangled re-encoding would also shift every recorded span.
        source = src_bytes.decode("utf-8", "replace")
    else:
        src_bytes = source.encode("utf-8")
    h = hashlib.sha256(src_bytes).hexdigest()[:16]
    try:
        tree = get_parser(lang).parse(src_bytes)
    except Exception as e:
        # Was `return None`, which the indexer could not tell apart from "not a source
        # file" and so dropped with a bare `continue`: no files row, no record anywhere,
        # and the identical read+parse+failure repeated on every build for the life of
        # the repo. Raise so the caller can record the failure against this hash.
        raise GraphParseError(f"{lang} parser failed on {path}: {e}") from e
    root = tree.root_node

    # ---- nodes, from tags.scm (REQUIRED: no query => packaging bug, not
    #      "a file without symbols"; recorded in MISSING_SYMBOL_QUERIES) ----
    tag_q = _query(lang, "tags", required=True)
    caps = _captures(tag_q, root)
    defs = []
    unit_by_name = {}
    
    # Legacy GitHub Semantic style: @name.definition.<kind>
    for cname, nodes in caps.items():
        if cname.startswith("name.definition."):
            kind = cname.split("name.definition.", 1)[1]
            for n in nodes:
                defs.append((n, kind))
        if cname.startswith("definition."):
            for n in nodes:
                unit_by_name[(n.start_byte, n.end_byte)] = n
                
    # Standard Tree-Sitter style: Match object contains @definition.<kind> AND @name
    for match in _matches(tag_q, root):
        def_node = None
        name_node = None
        kind = None
        
        for cname, nodes in match.items():
            if cname.startswith("definition."):
                def_node = nodes[0]
                kind = cname.split("definition.", 1)[1]
            elif cname == "name":
                name_node = nodes[0]
                
        if def_node and name_node and kind:
            # If not already added by legacy style
            if not any(n == name_node for n, _ in defs):
                defs.append((name_node, kind))
                unit_by_name[(def_node.start_byte, def_node.end_byte)] = def_node

    def txt(n):
        """tree-sitter gives BYTE offsets - slice bytes, never the str."""
        return src_bytes[n.start_byte:n.end_byte].decode("utf-8", "replace")

    def _find_identifiers(n, max_ids=40):
        out = set()
        stack = [n]
        while stack and len(out) < max_ids:
            curr = stack.pop()
            if curr.type in ("identifier", "type_identifier", "property_identifier", "field_identifier"):
                out.add(curr.text.decode("utf-8", "replace"))
            stack.extend(curr.children)
        return out

    raw_nodes = []
    for name_node, kind in defs:
        unit = name_node
        p = name_node.parent
        while p is not None and (p.start_byte, p.end_byte) not in unit_by_name:
            p = p.parent
        if p is not None:
            unit = p
            
        used_ids = _find_identifiers(unit)
        used_str = " ".join(used_ids)
        
        raw_nodes.append(dict(
            name=txt(name_node),
            kind=kind,
            start_byte=unit.start_byte, end_byte=unit.end_byte,
            start_line=unit.start_point[0] + 1, end_line=unit.end_point[0] + 1,
            sig=txt(unit).split("\n")[0][:200],
            doc=f"USES: {used_str}"[:800]))

    # CONTAINS purely from byte containment - no language knowledge needed
    raw_nodes.sort(key=lambda d: (d["start_byte"], -(d["end_byte"])))
    for i, nd in enumerate(raw_nodes):
        parent = None
        for j in range(i - 1, -1, -1):
            c = raw_nodes[j]
            if c["start_byte"] <= nd["start_byte"] and c["end_byte"] >= nd["end_byte"]:
                parent = j
                break
        nd["parent_idx"] = parent
    for nd in raw_nodes:
        chain, k = [nd["name"]], nd["parent_idx"]
        while k is not None:
            chain.append(raw_nodes[k]["name"]); k = raw_nodes[k]["parent_idx"]
        nd["qname"] = ".".join(reversed(chain))
        nd["batch_start"] = max(1, (nd["start_line"] - 1) // BATCH + 1)
        nd["batch_end"] = max(1, (nd["end_line"] - 1) // BATCH + 1)

    # ---- relations, from relations.scm ----
    rel_q = _query(lang, "relations")
    rels = []
    for cd in _matches(rel_q, root):
        mods  = [txt(n) for n in cd.get("import.module", [])]
        names = [txt(n) for n in cd.get("import.name", [])]
        childs = [txt(n) for n in cd.get("inherit.child", [])]
        bases  = [txt(n) for n in cd.get("inherit.base", [])]
        line = 0
        for m in mods:
            if names:
                for nm in names:
                    rels.append(dict(kind="import", module=m, name=nm, child=None, line=line))
            else:
                rels.append(dict(kind="import", module=m, name=None, child=None, line=line))
        for ch in childs:
            for b in bases:
                rels.append(dict(kind="inherit", module=None, name=b, child=ch, line=line))
        if bases and not childs:
            for b in bases:
                rels.append(dict(kind="inherit", module=None, name=b, child=None, line=line))
    return lang, h, source.count("\n") + 1, raw_nodes, rels
