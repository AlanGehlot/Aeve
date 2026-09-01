"""
canonical_diff.py — the PRIMARY bug-finding signal.

A regression is invisible to static analysis (an inverted `!=`, a `-1`, a dropped
call are all valid, self-consistent code), so the only reliable way to find one
is to compare against a REFERENCE of what the code should be. This module does
that deterministically:

  DIFF LANE (a git baseline exists — the common case):
    canonicalise the baseline and the working copy of each changed file to a
    STATEMENT-anchored, DECLARATION-canonicalised IR, then diff. The output is
    line-precise, whitespace/comment/rename-insensitive, and — because it only
    surfaces CHANGED code — it cannot raise a false positive on an idiom that was
    always there. This is language-agnostic (tree-sitter, the same parser pack
    find_symbol/the CPG use).

No LLM in the diff detection path — a divergence from the known-good baseline IS
the bug, and the deterministic revert restores it.

When there is NO baseline (the cold start), detection cannot be proven this way;
that lane lives in `localize.py`, which reuses the canonical-IR built here
(`function_units`, `prefilter_files`) to RETRIEVE the code a symptom is about and
hands it to a guarded model pass. This module stays purely deterministic.

`find_bugs_by_diff(root)` returns auditor.Finding objects, so the existing
region-fixer consumes them unchanged.
"""
from __future__ import annotations

import difflib
import hashlib
import os
import subprocess
from typing import Dict, List, Optional, Tuple

try:
    from memory.logger import get_logger
    logger = get_logger(__name__)
except Exception:
    import logging
    logger = logging.getLogger("canonical_diff")


# --------------------------------------------------------------------------- #
# CACHE — OFF BY DEFAULT. The canonical IR is derived from the source, so it is
# the customer's IP; the default keeps it entirely in RAM and re-derives it on
# the fly (CPU is faster than disk, and nothing proprietary ever touches disk).
#
# The ONLY reason to persist is a huge (~GB) mono-repo where re-parsing every run
# is too slow. Then a B2B build flips `configure_cache(persist=True, ...)`, and
# the persisted units go to an OPTIONAL encrypted BINARY store (marshal + zlib,
# Fernet-encrypted when a key is set) — never plaintext JSON. Keyed by a content
# hash, so a file that hasn't changed is a straight lookup.
# --------------------------------------------------------------------------- #
class _CanonCache:
    def __init__(self):
        self._mem: Dict[str, object] = {}       # always in RAM
        self._persist = False
        self._encrypt = False
        self._db = None
        self._fernet = None
        self._max_mem = 20000

    def configure(self, persist=False, encrypt=False, path=None, key=None):
        self._persist = bool(persist)
        self._encrypt = bool(encrypt)
        self._db = None
        self._fernet = None
        if not self._persist:
            return                               # RAM-only: touch no disk at all
        try:
            import sqlite3
            self._db = sqlite3.connect(path or ":memory:", check_same_thread=False)
            self._db.execute("CREATE TABLE IF NOT EXISTS u (k TEXT PRIMARY KEY, v BLOB)")
            self._db.commit()
        except Exception as e:
            logger.warning(f"canon cache: persistence disabled ({e}); RAM-only.")
            self._db = None
            self._persist = False
        if self._encrypt:
            try:
                from cryptography.fernet import Fernet
                self._fernet = Fernet(key) if key else None
                if self._fernet is None:
                    logger.warning("canon cache: encrypt requested but no key; "
                                   "storing compressed binary (unencrypted).")
            except Exception as e:
                logger.warning(f"canon cache: encryption unavailable ({e}).")

    def _enc(self, obj) -> bytes:
        import marshal, zlib
        b = zlib.compress(marshal.dumps(obj))
        return self._fernet.encrypt(b) if self._fernet else b

    def _dec(self, blob: bytes):
        import marshal, zlib
        b = self._fernet.decrypt(blob) if self._fernet else blob
        return marshal.loads(zlib.decompress(b))

    def get(self, key: str):
        v = self._mem.get(key)
        if v is not None:
            return v
        if self._db is not None:
            try:
                row = self._db.execute("SELECT v FROM u WHERE k=?", (key,)).fetchone()
                if row:
                    val = self._dec(row[0])
                    self._mem[key] = val
                    return val
            except Exception:
                pass
        return None

    def put(self, key: str, val):
        if len(self._mem) < self._max_mem:
            self._mem[key] = val
        if self._db is not None:
            try:
                self._db.execute("INSERT OR REPLACE INTO u VALUES (?,?)",
                                 (key, self._enc(val)))
                self._db.commit()
            except Exception:
                pass


_CACHE = _CanonCache()


def configure_cache(persist: bool = False, encrypt: bool = False,
                    path: Optional[str] = None, key: Optional[bytes] = None):
    """Enable persistent caching (B2B). Default off -> pure RAM, nothing on disk.
    When on, units are stored as encrypted (if key) compressed BINARY, not JSON."""
    _CACHE.configure(persist=persist, encrypt=encrypt, path=path, key=key)
    logger.info(f"canon cache: persist={persist} encrypt={bool(encrypt and key)}")


_CONFIGURED = [False]


def _ensure_configured():
    """Apply the persistent-cache toggle from Aeve config ONCE. Default (consumer
    build) leaves it RAM-only; a B2B build sets config.canon_cache=True to persist
    the unit cache to an encrypted binary store for huge mono-repos."""
    if _CONFIGURED[0]:
        return
    _CONFIGURED[0] = True
    try:
        from config import DEFAULT_CONFIG as cfg
        if not bool(getattr(cfg, "canon_cache", False)):
            return                               # consumer default: RAM only
        path = str(getattr(cfg, "canon_cache_path", "") or "").strip() or None
        if not path:
            try:
                import bootstrap
                path = str(bootstrap.get_app_dir() / "canon_cache.bin")
            except Exception:
                path = None
        key = None
        if bool(getattr(cfg, "canon_cache_encrypt", False)):
            try:                                 # reuse Aeve's local secret if present
                from secretstore import get_or_create_key
                key = get_or_create_key("canon_cache")
            except Exception:
                key = None
        configure_cache(persist=True,
                        encrypt=bool(getattr(cfg, "canon_cache_encrypt", False)),
                        path=path, key=key)
    except Exception as e:
        logger.debug(f"canon cache config skipped: {e}")


# --------------------------------------------------------------------------- #
# language handling — tree-sitter, 80+ langs; fuzzy node-type matching so a new
# grammar degrades gracefully instead of failing.
# --------------------------------------------------------------------------- #
def _lang_of(path: str) -> Optional[str]:
    try:
        from thinking.executor import _guess_lang, _is_code_path
        if not _is_code_path(path):
            # still allow build files we care about
            base = os.path.basename(path).lower()
            if base in ("makefile", "cmakelists.txt", "setup.py", "meson.build"):
                return _guess_lang(path) if path.endswith(".py") else "make"
            return None
        return _guess_lang(path)
    except Exception:
        ext = os.path.splitext(path)[1].lower()
        return {".c": "c", ".h": "c", ".cpp": "cpp", ".cc": "cpp", ".hpp": "cpp",
                ".py": "python", ".js": "javascript", ".ts": "typescript",
                ".go": "go", ".rs": "rust", ".java": "java"}.get(ext)


def _parser(lang: str):
    from tree_sitter_language_pack import get_parser
    return get_parser(lang)


def _is_decl(t: str) -> bool:
    return ("declaration" in t or "parameter" in t
            or t in ("let_declaration", "short_var_declaration",
                     "lexical_declaration", "variable_declaration"))


def _is_stmt(t: str) -> bool:
    if t.endswith("_statement") or t == "declaration":
        return True
    return t in ("preproc_def", "preproc_function_def", "field_declaration",
                 "expression_statement")


def _is_func(t: str) -> bool:
    return t in ("function_definition", "method_definition", "function_declaration",
                 "function_item", "method_declaration", "constructor_declaration")


# --------------------------------------------------------------------------- #
# canonicalisation
# --------------------------------------------------------------------------- #
def _leaves(node):
    st, out = [node], []
    while st:
        n = st.pop()
        if n.child_count:
            st.extend(reversed(n.children))
        else:
            out.append(n)
    return out


def _declared_names(decl_node) -> set:
    """The identifier(s) a declaration BINDS. Field-based first (declarator/name/
    pattern), then a shallow scan; language-agnostic best-effort."""
    names = set()
    for fld in ("declarator", "name", "pattern"):
        d = decl_node.child_by_field_name(fld)
        x = d
        seen = 0
        while x is not None and seen < 6:
            seen += 1
            if x.type in ("identifier", "field_identifier", "type_identifier"):
                names.add(x.text.decode()); break
            nxt = x.child_by_field_name("declarator") or x.child_by_field_name("name")
            if nxt is None:
                ids = [c for c in x.children if "identifier" in c.type]
                if ids:
                    names.add(ids[0].text.decode())
                break
            x = nxt
    if not names:                                   # fallback: first identifier child
        for lf in _leaves(decl_node):
            if lf.type == "identifier":
                names.add(lf.text.decode()); break
    return names


def _decl_anchor(decl_node, scope: Dict[str, str]) -> Tuple[set, str]:
    """Content hash of a declaration, its own name erased and prior locals resolved
    to their anchors — rename- and insertion-robust identity for a binding."""
    names = _declared_names(decl_node)
    toks = []
    for lf in _leaves(decl_node):
        if lf.type == "comment":
            continue
        t = lf.text.decode("utf-8", "replace")
        if not t.strip():
            continue
        if lf.type == "identifier" and t in names:
            toks.append("DEF")
        elif lf.type == "identifier" and t in scope:
            toks.append(scope[t])
        else:
            toks.append(t)
    h = hashlib.blake2s(" ".join(toks).encode(), digest_size=3).hexdigest()
    return names, f"DEF@{h}"


def _scope_map(func_node) -> Dict[str, str]:
    """name -> content anchor for every local/parameter, forward pass in source
    order (declare-before-use) so anchors resolve transitively."""
    nodes = []
    st = [func_node]
    while st:
        n = st.pop()
        if _is_decl(n.type):
            nodes.append(n)
        st.extend(n.children)
    nodes.sort(key=lambda n: n.start_byte)
    m: Dict[str, str] = {}
    for dn in nodes:
        names, anchor = _decl_anchor(dn, m)
        for nm in names:
            m.setdefault(nm, anchor)
    return m


def _canon(node, scope: Dict[str, str]) -> str:
    out = []
    for lf in _leaves(node):
        if lf.type == "comment":
            continue
        t = lf.text.decode("utf-8", "replace")
        if not t.strip():
            continue
        out.append(scope[t] if (lf.type == "identifier" and t in scope) else t)
    return " ".join(out)


def _functions(root) -> List[Tuple[str, object]]:
    out, st = [], [root]
    while st:
        n = st.pop()
        if _is_func(n.type):
            name = "<anon>"
            d = n.child_by_field_name("declarator") or n.child_by_field_name("name")
            x = d
            seen = 0
            while x is not None and seen < 6:
                seen += 1
                if "identifier" in x.type:
                    name = x.text.decode(); break
                nx = x.child_by_field_name("declarator") or x.child_by_field_name("name")
                if nx is None:
                    ids = [c for c in x.children if "identifier" in c.type]
                    name = ids[0].text.decode() if ids else name
                    break
                x = nx
            out.append((name, n))
            continue
        st.extend(n.children)
    return out


def _statements(node, scope, src_bytes=None, within_bytes=None):
    """(line, canonical, raw_text). raw_text is the exact source of the statement,
    for a deterministic revert; canonical is for alignment/description."""
    out, st, seen = [], [node], set()
    while st:
        n = st.pop()
        if _is_stmt(n.type) and (n.start_byte, n.end_byte) not in seen:
            if within_bytes is None or (within_bytes[0] <= n.start_byte
                                        and n.end_byte <= within_bytes[1]):
                seen.add((n.start_byte, n.end_byte))
                raw = (src_bytes[n.start_byte:n.end_byte].decode("utf-8", "replace")
                       if src_bytes is not None else "")
                out.append((n.start_point[0] + 1, _canon(n, scope), raw))
        st.extend(n.children)
    out.sort(key=lambda x: x[0])
    return out


# --------------------------------------------------------------------------- #
# the diff
# --------------------------------------------------------------------------- #
def _file_units(content: str, lang: str) -> Dict:
    """Cacheable per-file structure: {funcs: {name: [(line,canon,raw)]}, top: [...],
    whole: <canon string>}. Keyed by a content hash. RAM-only by default; a B2B
    build can back the cache with an encrypted binary store. Everything stored is
    a plain tuple/list of int/str, so it marshals to binary cleanly."""
    key = hashlib.blake2s((lang + "\x00" + content).encode("utf-8", "replace"),
                          digest_size=16).hexdigest()
    u = _CACHE.get(key)
    if u is not None:
        return u
    cb = content.encode("utf-8", "replace")
    try:
        root = _parser(lang).parse(cb).root_node
    except Exception as e:
        logger.debug(f"canonical_diff parse skipped ({lang}): {e}")
        return {"funcs": {}, "top": [], "whole": ""}
    funcs, fn_bytes = {}, []
    for name, node in _functions(root):
        fn_bytes.append((node.start_byte, node.end_byte))
        funcs.setdefault(name, _statements(node, _scope_map(node), cb))
    top, st, seen = [], [root], set()
    while st:
        n = st.pop()
        if _is_stmt(n.type) and (n.start_byte, n.end_byte) not in seen:
            seen.add((n.start_byte, n.end_byte))
            if not any(a <= n.start_byte and n.end_byte <= b for a, b in fn_bytes):
                top.append((n.start_point[0] + 1, _canon(n, {}),
                            cb[n.start_byte:n.end_byte].decode("utf-8", "replace")))
        st.extend(n.children)
    top.sort(key=lambda x: x[0])
    u = {"funcs": funcs, "top": top, "whole": _canon(root, {})}
    _CACHE.put(key, u)
    return u


def diff_sources(baseline: str, current: str, lang: str) -> List[Dict]:
    """Change records between baseline and current, each:
       {line, kind, old_canon, new_canon, old_raw, new_raw}. Parsing/canonicalising
    both sides goes through the (RAM-by-default) unit cache."""
    bu = _file_units(baseline, lang)
    cu = _file_units(current, lang)
    out: List[Dict] = []

    for name, cs in cu["funcs"].items():
        bs = bu["funcs"].get(name)
        if bs is None:
            continue
        bc, cc = [x[1] for x in bs], [x[1] for x in cs]
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=bc, b=cc).get_opcodes():
            if tag == "equal":
                continue
            if tag == "delete":
                out.append({"line": bs[i1][0], "kind": "remove", "old_canon": bc[i1],
                            "new_canon": "", "old_raw": bs[i1][2], "new_raw": ""})
                continue
            for j in range(j1, j2):
                is_repl = tag == "replace" and i1 < i2
                out.append({"line": cs[j][0], "kind": "replace" if is_repl else "add",
                            "old_canon": bc[i1] if is_repl else "", "new_canon": cc[j],
                            "old_raw": bs[i1][2] if is_repl else "", "new_raw": cs[j][2]})

    b_top_c = {c for _, c, _ in bu["top"]}
    for line, c, raw in cu["top"]:
        if c not in b_top_c:
            near = max(bu["top"], key=lambda x: difflib.SequenceMatcher(a=x[1], b=c).ratio(),
                       default=(0, "", ""))
            if 0.4 < difflib.SequenceMatcher(a=near[1], b=c).ratio() < 1.0:
                out.append({"line": line, "kind": "replace", "old_canon": near[1],
                            "new_canon": c, "old_raw": near[2], "new_raw": raw})

    if not out and bu["whole"] != cu["whole"]:
        bl, cl = baseline.splitlines(keepends=True), current.splitlines(keepends=True)
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=bl, b=cl).get_opcodes():
            if tag == "equal":
                continue
            out.append({"line": j1 + 1,
                        "kind": "replace" if tag == "replace" else
                        ("remove" if tag == "delete" else "add"),
                        "old_canon": "".join(bl[i1:i2]).strip(),
                        "new_canon": "".join(cl[j1:j2]).strip(),
                        "old_raw": "".join(bl[i1:i2]), "new_raw": "".join(cl[j1:j2])})
    return out


# --------------------------------------------------------------------------- #
# function-granularity canonical-IR index — the substrate the COLD-LANE
# localizer ranks a symptom against (no git baseline needed).
# --------------------------------------------------------------------------- #
_SKIP_WALK = {"__pycache__", ".git", ".venv", "venv", "node_modules", "dist",
              "build", ".mypy_cache", ".pytest_cache", "site-packages", "vendor",
              "third_party", "third-party", "thirdparty", "deps", "_deps",
              "external", "externals", "extern", "subprojects", "bundled", ".tox",
              ".idea", ".aeve"}

_TOKEN_RE = None


def _ident_tokens(text: str) -> set:
    """Identifier tokens plus camelCase / snake_case sub-tokens, lower-cased. A
    symptom hint 'discountRate' must match a function named discount_rate, so we
    split both to the same atoms. This is the rename/naming-style bridge that lets
    the LLM's plain-English hints hit the real code regardless of casing style."""
    global _TOKEN_RE
    import re as _re
    if _TOKEN_RE is None:
        _TOKEN_RE = _re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
    out = set()
    for w in _TOKEN_RE.findall(text or ""):
        wl = w.lower()
        if len(wl) >= 2:
            out.add(wl)
        # snake pieces
        for p in wl.split("_"):
            if len(p) >= 3:
                out.add(p)
        # camel pieces
        for p in _re.findall(r"[a-z]+|[A-Z][a-z]*|[0-9]+", w):
            pl = p.lower()
            if len(pl) >= 3:
                out.add(pl)
    return out


def prefilter_files(root: str, hint_tokens: set, cap: int = 40,
                    max_bytes: int = 400_000) -> List[str]:
    """CHEAP (no parse) narrowing: rank source files by how many symptom HINT
    tokens their raw text contains, return the top `cap` relpaths. This is the
    "let the model point at the suspicious files first" step — on a 100k-file
    mono-repo it is what stops us from canonicalising the whole tree every run.
    Empty hint set -> return [] (caller then indexes a bounded default set)."""
    if not hint_tokens:
        return []
    root = os.path.abspath(root)
    scored: List[Tuple[int, str]] = []
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in _SKIP_WALK]
        for fn in fns:
            p = os.path.join(dp, fn)
            if _lang_of(p) is None:
                continue
            try:
                if os.path.getsize(p) > max_bytes:
                    continue
                low = open(p, "r", encoding="utf-8", errors="replace").read().lower()
            except Exception:
                continue
            hits = sum(1 for h in hint_tokens if h in low)
            if hits:
                scored.append((hits, os.path.relpath(p, root).replace("\\", "/")))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [rel for _, rel in scored[:cap]]


def function_units(root: str, only_files: Optional[List[str]] = None,
                   max_files: int = 4000, max_bytes: int = 400_000) -> List[Dict]:
    """Canonical-IR index at FUNCTION granularity for the cold-lane localizer:
    {file, name, line, end_line, canon, raw} for every function. `canon` is the
    name-erased, declaration-anchored statement stream (so ranking is robust to
    renames and formatting); `raw` is the exact source (the fixer's context).
    Reuses the RAM-by-default unit cache. `only_files` (relpaths, e.g. from
    prefilter_files) restricts the walk to the suspicious set for scale."""
    _ensure_configured()
    root = os.path.abspath(root)
    out: List[Dict] = []
    allow = set(only_files) if only_files else None

    def _emit(rel: str, abspath: str) -> bool:
        lang = _lang_of(abspath)
        if not lang:
            return True
        try:
            if os.path.getsize(abspath) > max_bytes:
                return True
            src = open(abspath, "r", encoding="utf-8", errors="replace").read()
            cb = src.encode("utf-8", "replace")
            root_node = _parser(lang).parse(cb).root_node
        except Exception:
            return True
        for name, node in _functions(root_node):
            if not name or name == "<anon>":
                continue
            stmts = _statements(node, _scope_map(node), cb)
            canon = " ".join(c for _, c, _ in stmts if c)
            raw = cb[node.start_byte:node.end_byte].decode("utf-8", "replace")
            out.append({"file": rel, "name": name,
                        "line": node.start_point[0] + 1,
                        "end_line": node.end_point[0] + 1,
                        "canon": canon, "raw": raw})
        return True

    if allow is not None:
        # normalise + dedup: callers union files from several sources (prefilter,
        # ripgrep, find_symbol, git diff) that spell the same path differently
        # ("proc.c" vs "./proc.c" vs absolute). Indexing one file twice would
        # produce duplicate candidates -> duplicate fixes (double-inserted call).
        seen_abs = set()
        norm: List[str] = []
        for rel in allow:
            ab = os.path.normpath(rel if os.path.isabs(rel)
                                  else os.path.join(root, rel))
            if ab in seen_abs:
                continue
            seen_abs.add(ab)
            try:
                r = os.path.relpath(ab, root).replace("\\", "/")
            except Exception:
                r = str(rel).replace("\\", "/")
            norm.append(r)
        for rel in norm[:max_files]:
            _emit(rel, os.path.join(root, rel))
        return out

    n = 0
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in _SKIP_WALK]
        for fn in sorted(fns):
            p = os.path.join(dp, fn)
            if _lang_of(p) is None:
                continue
            rel = os.path.relpath(p, root).replace("\\", "/")
            _emit(rel, p)
            n += 1
            if n >= max_files:
                logger.warning(f"function_units: hit max_files={max_files}; "
                               f"remaining files not indexed (raise the cap).")
                return out
    return out


# --------------------------------------------------------------------------- #
# git baseline
# --------------------------------------------------------------------------- #
def _git(root: str, *args) -> Optional[str]:
    try:
        r = subprocess.run(["git", "-C", root, *args], capture_output=True,
                           text=True, timeout=15)
        return r.stdout if r.returncode == 0 else None
    except Exception:
        return None


def git_root(path: str) -> Optional[str]:
    out = _git(path, "rev-parse", "--show-toplevel")
    return out.strip() if out else None


def has_baseline(root: str) -> bool:
    """A baseline exists if the repo is under git OR a custom verified snapshot was
    captured for it. Either one turns on the deterministic diff+revert lane."""
    if git_root(root) is not None:
        return True
    try:
        from thinking import snapshot as _snap
        return _snap.has_snapshot(root)
    except Exception:
        return False


# --------------------------------------------------------------------------- #
# baseline provider — git is the free/authoritative fast path; the custom
# verified snapshot (thinking/snapshot.py) is the fallback for repos without
# usable git history (the B2B case). Both feed the SAME diff/revert code.
# --------------------------------------------------------------------------- #
def _baseline_provider(root: str, ref: str = "HEAD"):
    """Return (kind, changed()->[abspath], base_of(abspath)->Optional[str]) or None.
    Prefers git; falls back to the custom snapshot store."""
    gr = git_root(root)
    if gr:
        def _changed():
            return [os.path.join(gr, rel) for rel in _changed_files(gr, ref)]

        def _base_of(abspath):
            rel = os.path.relpath(os.path.abspath(abspath), gr).replace("\\", "/")
            return _git(gr, "show", f"{ref}:{rel}")

        return ("git", _changed, _base_of)

    try:
        from thinking import snapshot as _snap
        if _snap.has_snapshot(root):
            aroot = os.path.abspath(root)

            def _changed():
                out = []
                for rel in _snap.snapshot_files(root):
                    ab = os.path.join(aroot, rel)
                    if not os.path.isfile(ab):
                        continue                       # deleted vs baseline -> skip
                    try:
                        cur = open(ab, "r", encoding="utf-8", errors="replace").read()
                    except Exception:
                        continue
                    if cur != _snap.baseline_content(root, rel):
                        out.append(ab)
                return out

            def _base_of(abspath):
                rel = os.path.relpath(os.path.abspath(abspath), aroot).replace("\\", "/")
                return _snap.baseline_content(root, rel)

            logger.info("canonical-diff: using CUSTOM verified snapshot as baseline "
                        "(no git).")
            return ("snapshot", _changed, _base_of)
    except Exception as e:
        logger.debug(f"snapshot baseline unavailable: {e}")
    return None


def baseline_kind(root: str, ref: str = "HEAD") -> Optional[str]:
    """'snapshot' (a verified known-good snapshot the user captured), 'git' (raw
    HEAD — a REFERENCE, not proven good), or None. The caller trusts a snapshot
    enough to auto-revert to it; raw git HEAD is only used to DETECT + seed."""
    p = _baseline_provider(root, ref)
    return p[0] if p else None


def _changed_files(gitroot: str, ref: str) -> List[str]:
    files = []
    for cmd in (["diff", "--name-only", ref], ["diff", "--name-only"],
                ["diff", "--name-only", "--cached"]):
        out = _git(gitroot, *cmd)
        if out:
            files += [ln for ln in out.splitlines() if ln.strip()]
    # de-dup, keep order
    seen, uniq = set(), []
    for f in files:
        if f not in seen:
            seen.add(f); uniq.append(f)
    return uniq


def find_bugs_by_diff(root: str, ref: str = "HEAD", max_files: int = 5000):
    """PRIMARY signal: diff each changed file against its baseline (git if present,
    else the custom verified snapshot) and return auditor.Finding objects for every
    diverged statement. Empty list when there is no baseline or nothing changed
    (caller then falls back to the cold lane).

    max_files is a runaway backstop, not a scan limit -- a regex sweep can touch
    hundreds of files and every one must be checked. If it IS hit, we LOG it (never
    silently cover only part of the repo and report "done")."""
    from thinking.auditor import Finding, Signal
    _ensure_configured()
    prov = _baseline_provider(root, ref)
    if not prov:
        return []
    kind, changed_fn, base_of = prov
    changed = changed_fn()
    if not changed:
        return []
    if len(changed) > max_files:
        logger.warning(f"canonical-diff: {len(changed)} files changed but capped at "
                       f"{max_files}; {len(changed) - max_files} NOT scanned. Raise "
                       f"max_files to cover them all.")
    out = []
    for abspath in changed[:max_files]:
        lang = _lang_of(abspath)
        if not lang or not os.path.isfile(abspath):
            continue
        base = base_of(abspath)
        if base is None:
            continue                                # new file: nothing to diff
        try:
            with open(abspath, "r", encoding="utf-8", errors="replace") as f:
                cur = f.read()
        except Exception:
            continue
        # emit the path the region-fixer expects: relative to the AUDIT root
        # (which resolves against the workspace), not the baseline root.
        try:
            frel = os.path.relpath(abspath, os.path.abspath(root))
            if frel.startswith(".."):
                frel = abspath
        except Exception:
            frel = abspath
        frel = frel.replace("\\", "/")
        for rec in diff_sources(base, cur, lang):
            line = int(rec["line"] or 0)
            why = _describe(rec)
            f = Finding(
                file=frel, line=line, title=why,
                signals=[Signal("diff", frel, line, why, "canonical-diff")],
                score=6.0,                          # a real change vs baseline = HIGH
                enrichment=f"baseline: {rec['old_canon'][:160]}\n"
                           f"current: {rec['new_canon'][:160]}")
            # revert instructions the deterministic fixer uses (no LLM):
            f._revert = {"file": frel, "line": line, "kind": rec["kind"],
                         "search": rec["new_raw"], "replace": rec["old_raw"]}
            out.append(f)
    logger.info(f"canonical-diff: {len(out)} diverged site(s) across "
                f"{len(changed)} changed file(s) vs {kind} baseline.")
    return out


def _describe(rec: Dict) -> str:
    """Short human label for a change record."""
    if rec["kind"] == "remove":
        return f"a statement was REMOVED vs baseline: {rec['old_canon'][:80]}"
    if rec["kind"] == "add":
        return f"a statement was ADDED (not in baseline): {rec['new_canon'][:80]}"
    ba, ca = rec["old_canon"].split(), rec["new_canon"].split()
    delta = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=ba, b=ca).get_opcodes():
        if tag == "equal":
            continue
        if i1 < i2:
            delta.append("-" + " ".join(ba[i1:i2]))
        if j1 < j2:
            delta.append("+" + " ".join(ca[j1:j2]))
    return "changed vs baseline: " + "  ".join(delta)[:120]


async def revert_findings(root: str, findings, ref: str = "HEAD") -> int:
    """DETERMINISTIC fix: restore each diverged file to its baseline (git if
    present, else the custom verified snapshot). Operates on whole-file content
    against the real baseline (not the per-statement search/replace, which corrupts
    when the statement alignment is noisy) so it handles modify / injected-code /
    removed-line uniformly and can never duplicate or mangle a block. No LLM -- the
    correct code is known-good, so a weak model can't hallucinate a struct rewrite.
    Returns files restored."""
    from thinking.executor import execute_tool
    prov = _baseline_provider(root, ref)
    if not prov:
        return 0
    _kind, _changed_fn, base_of = prov
    by_file: Dict[str, set] = {}
    for f in findings:
        rv = getattr(f, "_revert", None)
        if rv:
            by_file.setdefault(rv["file"], set()).add(int(rv.get("line") or 0))
    n = 0
    for frel, flagged in by_file.items():
        abspath = os.path.join(os.path.abspath(root), frel) if not os.path.isabs(frel) else frel
        base = base_of(abspath)
        if base is None:
            continue
        try:
            cur = open(abspath, "r", encoding="utf-8", errors="replace").read()
        except Exception:
            continue
        # find_bugs_by_diff flags EVERY divergence from baseline, so the findings
        # for a file == its full divergence. Restoring the file to baseline reverts
        # exactly those findings -- and does it without the line-matching fragility
        # that leaves a commented-out line behind. (When a run must keep some
        # intended change, the JUDGE filters findings BEFORE calling this.)
        _ = flagged  # (kept for signature symmetry / future per-hunk mode)
        if base != cur:
            try:
                res = str(await execute_tool(
                    "aeve_write", {"file": frel, "overwrite": True, "content": base}))
                if not res.startswith("Error"):
                    n += 1
                    logger.info(f"canonical-diff revert: {frel} restored to baseline.")
                else:
                    logger.debug(f"revert write failed on {frel}: {res[:120]}")
            except Exception as e:
                logger.debug(f"revert write raised on {frel}: {e}")
    logger.info(f"canonical-diff revert: {n} file(s) restored to baseline.")
    return n

