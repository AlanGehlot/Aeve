"""Reference graph over a Python repo, used to propagate retrieval score along
import/call edges instead of scoring every candidate in isolation.

WHY THIS EXISTS
---------------
c2e scores each function as a bag of words against the symptom. That is a
category error for bug localization: the symptom is observed at a boundary
("the shelly binary sensor shows unavailable") and the cause sits 2-4 hops
inward (the coordinator that never sets `last_update_success`). The words of
the symptom are in the boundary file by construction and in the causal file
essentially never, so a flat top-k can only ever find the place that REPORTS
the bug. Propagating over the reference graph is how the cause gets pulled up
behind the symptom that names it.

THE ONE RULE -- READ IT TWICE
-----------------------------
This is a RANKING signal and nothing else. It must NEVER filter, gate, prune or
drop a candidate. `boost` returns every unit it was given, re-sorted; a unit
with no edges keeps its original score unchanged and can still win.

That asymmetry is deliberate. Over-matching is cheap here: a spurious edge adds
a small amount of mass to a wrong file, which at worst moves it a few ranks and
is drowned by real signal from the other seeds. Under-matching is expensive:
a missing edge means the causal file gets zero propagated mass and stays
wherever the bag of words left it, which for a 122k-function repo is nowhere.
So the edge rules below are tuned to emit when in doubt.

That trade is ONLY valid while this is additive. The moment someone uses the
graph to decide which candidates survive -- "only keep units within 2 hops of a
seed" -- every one of those loose edges becomes a false negative generator and
every missing edge silently deletes the answer. If you are about to write that
code: don't. Add a score, let the ranker decide.

WHAT IS AND IS NOT MEASURED
---------------------------
Measured, on this machine, over 18,033 files (CPython 3.11 stdlib plus
dist-packages, which includes torch -- a good stand-in for ha_core's shape):

    cold build          134.6 s   (dominated by ast.parse; one time)
    warm build            0.45 s   (cache hit, no file read at all)
    boost, 200 units     12.5 ms
    boost, 18,033 units  66.3 ms
    import edges         36,505
    call edges           67,708   after discarding 352,688 ambiguous call sites
    attribute-type edges    700
    unparseable files         2   of 18,033
    max degree            6,755   isolated files 2,137

The 5:1 ratio of discarded to kept call sites is the uniqueness gate doing its
job, not a defect: `run`, `setup`, `close` are defined everywhere and carry no
information, and the surviving edges are the ones a name pins down exactly.

NOT measured: whether any of this improves localization recall on the eval
set, and whether alpha=0.5 / hops=2 / top_seed=25 are anywhere near right.
Those defaults were chosen for shape. Do not quote them as tuned.
"""

from __future__ import annotations

import ast
import hashlib
import json
import math
import os
import sys
import zlib
from collections import defaultdict
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

__all__ = ["RefGraph"]


#: Bumped whenever the on-disk layout OR the meaning of a cached field changes,
#: so an old .db is rebuilt instead of being read with assumptions that no
#: longer hold. Bump this if you change: the fact JSON produced by `_Facts`,
#: the resolution rules in `_resolve`, or the table definitions in `_open_db`.
#: Forgetting to bump does not raise -- it silently serves stale edges.
SCHEMA = 1

#: Annotation heads that carry no locatable type. `Optional[Coordinator]` should
#: reach `Coordinator`; it should not try to reach `Optional`. Everything not in
#: this set is looked up normally and simply misses if it is not a repo symbol,
#: so this list only has to cover names that WOULD collide with a real
#: definition somewhere in a large repo -- `Any` and `Set` are the realistic
#: ones, the rest are here for cheapness.
_TYPING_NOISE = frozenset({
    "Optional", "Union", "List", "Dict", "Set", "Tuple", "FrozenSet", "Type",
    "Sequence", "Iterable", "Iterator", "Mapping", "MutableMapping", "Callable",
    "Any", "ClassVar", "Final", "Annotated", "Awaitable", "Coroutine",
    "AsyncIterator", "AsyncGenerator", "Generator", "Literal", "TypeVar",
    "list", "dict", "set", "tuple", "frozenset", "type", "str", "int", "float",
    "bool", "bytes", "object", "None",
})

#: Per-hop frontier cap. A repo like ha_core has files imported by four figures
#: of other files (`homeassistant/const.py`, `helpers/entity.py`); expanding
#: every one of their neighbours at hop 2 touches most of the repo and makes
#: `boost` cost O(repo) instead of O(seeds x degree), which is the performance
#: contract. Keeping the highest-mass nodes is the right truncation because
#: 1/sqrt(deg) has already pushed hub-mediated mass to the bottom -- what gets
#: cut is precisely the mass that was about to be spread thinnest. UNMEASURED
#: on real data; raise it if a recall eval says the cut is biting.
_FRONTIER_CAP = 4096

#: Mass below this is not worth a dict entry -- at alpha=0.5 and typical
#: degrees it cannot change a rank.
_EPS = 1e-9


def _norm(p: str) -> str:
    """Repo-relative, forward slashes. Unit.file is already in this form."""
    return p.replace("\\", "/")


def _final_name(node: ast.AST) -> Optional[str]:
    """Last identifier of a call target: `a.b.c()` -> "c", `f()` -> "f".

    Everything else (a call on a subscript, a lambda, a call result) returns
    None. Those are the cases where no syntactic name exists to match against,
    so there is nothing to be gained by guessing.
    """
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _ann_names(node: ast.AST) -> List[str]:
    """Every identifier appearing in an annotation, typing noise removed.

    `Optional[Coordinator]`, `dict[str, Coordinator]` and a bare `Coordinator`
    all yield `["Coordinator"]`. Taking ALL names rather than trying to unwrap
    the generic properly is the cheap-over-match choice: a container annotation
    that mentions two repo types emits two edges, and two mildly-wrong edges
    cost less than the parser needed to tell them apart.
    """
    out = []
    for n in ast.walk(node):
        if isinstance(n, ast.Name) and n.id not in _TYPING_NOISE:
            out.append(n.id)
        elif isinstance(n, ast.Attribute) and n.attr not in _TYPING_NOISE:
            out.append(n.attr)
        elif isinstance(n, ast.Constant) and isinstance(n.value, str):
            # A string annotation ("Coordinator") under `from __future__ import
            # annotations` is the COMMON case in a mypy-strict codebase, not an
            # edge case. Parse it; a malformed one is just skipped.
            try:
                sub = ast.parse(n.value, mode="eval")
            except SyntaxError:
                continue
            out.extend(_ann_names(sub.body))
    return out


class _Facts:
    """Everything one file contributes, extracted in a single ast walk.

    Kept as plain data (and serialised to JSON in the cache) because resolution
    is GLOBAL -- whether a call name is unique depends on every other file --
    so a file's facts cannot be turned into edges until the whole set is known.
    Caching at this layer is what makes an incremental rebuild possible: one
    changed file re-parses one file, then resolution re-runs over dicts with no
    I/O at all.
    """

    __slots__ = ("defs", "calls", "imports", "self_attrs", "attr_types", "ok")

    def __init__(self) -> None:
        self.defs: List[str] = []           # def/class names bound in this file
        self.calls: List[str] = []          # final identifier of each call site
        self.imports: List[Tuple[int, Optional[str], List[str]]] = []
        self.self_attrs: List[str] = []     # `foo` in `self.foo.bar()`
        self.attr_types: Dict[str, List[str]] = {}   # `foo` -> annotated types
        self.ok = True

    def to_json(self) -> str:
        return json.dumps([self.defs, self.calls, self.imports,
                           self.self_attrs, self.attr_types, self.ok],
                          separators=(",", ":"))

    @classmethod
    def from_json(cls, s: str) -> "_Facts":
        d, c, i, sa, at, ok = json.loads(s)
        f = cls()
        f.defs, f.calls, f.self_attrs, f.attr_types, f.ok = d, c, sa, at, ok
        f.imports = [(lv, mod, names) for lv, mod, names in i]
        return f


def _extract(src: str) -> _Facts:
    """Parse one file into facts. A file that will not parse yields ok=False.

    Note the annotation map is per-FILE, not per-class. Two classes in one file
    with the same attribute name and different types will cross-contaminate.
    That is accepted: it costs one extra edge inside a single file's
    neighbourhood, and per-class scoping needs a scope stack that has to get
    nested classes, methods-defining-classes and `TYPE_CHECKING` bodies right
    to be worth anything.
    """
    f = _Facts()
    try:
        tree = ast.parse(src)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        # ValueError covers a source containing NUL; RecursionError is a real
        # outcome on machine-generated files with deeply nested literals.
        f.ok = False
        return f

    for n in ast.walk(tree):
        t = type(n)
        if t in (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef):
            f.defs.append(n.name)
        elif t is ast.Call:
            nm = _final_name(n.func)
            if nm:
                f.calls.append(nm)
            fn = n.func
            # `self.foo.bar()` -- record `foo` so the annotation map can say
            # what type it is. Deliberately only one level: `self.a.b.c()`
            # would need real type propagation, and that is the line where
            # this stops being a syntactic trick.
            if (isinstance(fn, ast.Attribute)
                    and isinstance(fn.value, ast.Attribute)
                    and isinstance(fn.value.value, ast.Name)
                    and fn.value.value.id == "self"):
                f.self_attrs.append(fn.value.attr)
        elif t is ast.AnnAssign and n.annotation is not None:
            tgt = n.target
            key = None
            if isinstance(tgt, ast.Name):
                key = tgt.id                          # class body: foo: T
            elif (isinstance(tgt, ast.Attribute)
                  and isinstance(tgt.value, ast.Name)
                  and tgt.value.id == "self"):
                key = tgt.attr                        # __init__: self.foo: T
            if key:
                f.attr_types.setdefault(key, []).extend(_ann_names(n.annotation))
        elif t is ast.Import:
            for a in n.names:
                f.imports.append((0, a.name, []))
        elif t is ast.ImportFrom:
            f.imports.append((n.level or 0, n.module,
                              [a.name for a in n.names]))

    # Dedupe now, not at resolve time. A file calls the same helper dozens of
    # times and each occurrence would otherwise be re-resolved and re-counted;
    # an edge is a boolean, so only the distinct set matters.
    f.defs = sorted(set(f.defs))
    f.calls = sorted(set(f.calls))
    f.self_attrs = sorted(set(f.self_attrs))
    f.attr_types = {k: sorted(set(v)) for k, v in f.attr_types.items()}
    return f


class RefGraph:
    """Import/call/attribute-type graph over a file set, with score propagation.

    Build once per repo (cached to SQLite), then call `boost` per query. Build
    is O(repo); `boost` is O(seeds x degree) and does not touch the file system.
    """

    def __init__(self, root: str, files: Sequence[str],
                 cache_db: Optional[str] = None,
                 attr_types: bool = True, verbose: bool = False) -> None:
        self.root = os.path.abspath(root)
        self.attr_types_on = attr_types
        self.verbose = verbose

        # Node identity is the repo-relative forward-slash path, because that
        # is exactly what `Unit.file` holds. Anything else forces a second
        # normalisation at query time, which is where a mismatch turns into a
        # silent zero boost that nobody notices because nothing errors.
        rels: List[str] = []
        seen: Set[str] = set()
        self._abs: Dict[str, str] = {}
        for p in files:
            ap = os.path.abspath(p)
            r = _norm(os.path.relpath(ap, self.root))
            if r in seen:
                continue
            seen.add(r)
            rels.append(r)
            self._abs[r] = ap
        rels.sort()
        self.rels: List[str] = rels
        self.nid: Dict[str, int] = {r: i for i, r in enumerate(rels)}

        self.edges_import: Set[Tuple[int, int]] = set()
        self.edges_call: Set[Tuple[int, int]] = set()
        self.edges_attr: Set[Tuple[int, int]] = set()
        self.adj: List[List[int]] = []
        self._n_parse_fail = 0
        self._n_ambiguous_calls = 0
        self._n_unique_defs = 0
        self._n_ambiguous_defs = 0
        self._n_missing = 0
        self.cache_state = "memory"

        self._build(cache_db)

    # ---- build ---- #

    def _sig(self) -> List[Tuple[str, float, int]]:
        """(rel, mtime, size) for every file, in node order.

        stat() on 15,800 files is ~0.1s and is the only way to know whether the
        cache is live. Hashing contents instead would cost a full read of the
        repo, which is the thing the cache exists to avoid.
        """
        out = []
        for r in self.rels:
            try:
                st = os.stat(self._abs[r])
                out.append((r, st.st_mtime, st.st_size))
            except OSError:
                self._n_missing += 1
                out.append((r, -1.0, -1))
        return out

    def _build(self, cache_db: Optional[str]) -> None:
        sig = self._sig()
        key = hashlib.sha1(
            ("\x00".join(f"{r}|{m!r}|{s}" for r, m, s in sig)
             + f"|schema={SCHEMA}|attr={int(self.attr_types_on)}")
            .encode("utf-8", "replace")).hexdigest()

        db = self._open_db(cache_db) if cache_db else None
        if db is not None:
            row = list(db.execute("SELECT blob FROM resolved WHERE k=?", (key,)))
            if row:
                self._load_resolved(row[0][0])
                self.cache_state = "hit"
                db.close()
                return
            self.cache_state = "miss"

        facts = self._facts(sig, db)
        self._resolve(facts)
        if db is not None:
            db.execute("INSERT OR REPLACE INTO resolved VALUES(?,?)",
                       (key, self._dump_resolved()))
            # One key per file-set signature would grow without bound across a
            # week of edits. The graph rebuilds in seconds from the facts
            # table, so keeping only the current one costs nothing.
            db.execute("DELETE FROM resolved WHERE k<>?", (key,))
            db.commit()
            db.close()

    @staticmethod
    def _open_db(path: str):
        import sqlite3
        d = os.path.dirname(os.path.abspath(path))
        if d:
            os.makedirs(d, exist_ok=True)
        db = sqlite3.connect(path)
        # This is a derived cache: if it is lost it rebuilds, so trade
        # durability for write speed the same way the FTS gate does.
        for pragma in ("journal_mode=WAL", "synchronous=OFF",
                       "temp_store=MEMORY", "cache_size=-65536"):
            db.execute(f"PRAGMA {pragma}")
        # Do NOT trust user_version alone. A db written before that pragma
        # existed reports 0, and `CREATE TABLE IF NOT EXISTS` then quietly
        # accepts the old shape -- which surfaces later as a missing column
        # rather than as a rebuild. Ask the table what it actually has.
        ver = list(db.execute("PRAGMA user_version"))[0][0]
        cols = {r[1] for r in db.execute("PRAGMA table_info(facts)")}
        if cols and (ver != SCHEMA or "json" not in cols):
            db.executescript("DROP TABLE IF EXISTS facts;"
                             "DROP TABLE IF EXISTS resolved;")
            db.commit()
        db.execute("CREATE TABLE IF NOT EXISTS facts("
                   "path TEXT PRIMARY KEY, mtime REAL, size INTEGER, json TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS resolved(k TEXT PRIMARY KEY, blob BLOB)")
        db.execute(f"PRAGMA user_version={SCHEMA}")
        db.commit()
        return db

    def _facts(self, sig, db) -> Dict[str, _Facts]:
        """Facts per file, re-parsing only what changed since the last build."""
        have: Dict[str, Tuple[float, int, str]] = {}
        if db is not None:
            for p, m, s, j in db.execute("SELECT path, mtime, size, json FROM facts"):
                have[p] = (m, s, j)

        out: Dict[str, _Facts] = {}
        fresh: List[Tuple[str, float, int, str]] = []
        for r, m, s in sig:
            hit = have.get(r)
            if hit is not None and hit[0] == m and hit[1] == s:
                out[r] = _Facts.from_json(hit[2])
                if not out[r].ok:
                    self._n_parse_fail += 1
                continue
            try:
                with open(self._abs[r], "rb") as fh:
                    src = fh.read().decode("utf-8", "replace")
            except OSError:
                f = _Facts()
                f.ok = False
                out[r] = f
                self._n_parse_fail += 1
                continue
            f = _extract(src)
            if not f.ok:
                self._n_parse_fail += 1
            out[r] = f
            fresh.append((r, m, s, f.to_json()))

        if db is not None:
            if fresh:
                db.executemany("INSERT OR REPLACE INTO facts VALUES(?,?,?,?)", fresh)
            stale = set(have) - set(out)
            if stale:
                db.executemany("DELETE FROM facts WHERE path=?",
                               [(p,) for p in stale])
            db.commit()
        if self.verbose:
            print(f"[refgraph] parsed {len(fresh)} / reused {len(out) - len(fresh)}"
                  f" / unparseable {self._n_parse_fail}", file=sys.stderr)
        return out

    # ---- resolution ---- #

    def _modmap(self) -> Dict[str, int]:
        """Dotted module name -> node id, for both modules and packages."""
        mm: Dict[str, int] = {}
        for r, i in self.nid.items():
            stem = r[:-3] if r.endswith(".py") else r
            parts = stem.split("/")
            if parts and parts[-1] == "__init__":
                parts = parts[:-1]
                if not parts:
                    continue
            mm[".".join(parts)] = i
        return mm

    @staticmethod
    def _package_of(rel: str) -> List[str]:
        parts = rel.split("/")
        if parts[-1] == "__init__.py":
            return parts[:-1]           # the package itself, not its parent
        return parts[:-1]

    def _resolve(self, facts: Dict[str, _Facts]) -> None:
        mm = self._modmap()

        # Name -> the single file that defines it, or AMBIGUOUS. Uniqueness is
        # the entire trick: across 122k functions, a name defined exactly once
        # makes a syntactic call-site match EXACT rather than a guess, with no
        # type inference and no import tracking. `async_setup_entry` is defined
        # ~1,500 times in ha_core and is correctly dropped; `_async_shelly_rpc`
        # is defined once and is a real edge.
        AMB = -1
        defs: Dict[str, int] = {}
        for r, f in facts.items():
            i = self.nid[r]
            for d in f.defs:
                prev = defs.get(d)
                if prev is None:
                    defs[d] = i
                elif prev != i:
                    defs[d] = AMB
        self._n_ambiguous_defs = sum(1 for v in defs.values() if v == AMB)
        self._n_unique_defs = len(defs) - self._n_ambiguous_defs

        for r, f in facts.items():
            src = self.nid[r]
            pkg = self._package_of(r)

            # ---- imports: exact, and near-complete in real Python ----
            for level, mod, names in f.imports:
                if level:
                    # `from . import x` inside pkg/a/b.py resolves against
                    # pkg/a; level 2 climbs one more. A level that climbs past
                    # the repo root is not an error to report, it just does not
                    # resolve to anything we own.
                    base = pkg[:len(pkg) - (level - 1)] if level > 1 else pkg
                    if len(pkg) - (level - 1) < 0:
                        continue
                    prefix = base + (mod.split(".") if mod else [])
                else:
                    prefix = mod.split(".") if mod else []
                if not prefix:
                    continue
                dotted = ".".join(prefix)
                tgt = mm.get(dotted)
                if tgt is not None and tgt != src:
                    self.edges_import.add((src, tgt))
                # `from pkg.mod import X` where X is itself a SUBMODULE is
                # indistinguishable from importing a symbol without reading
                # pkg.mod, so try both. Emitting the extra edge when X is a
                # symbol is impossible -- `pkg.mod.X` would have to also be a
                # file -- so this is free precision, not an over-match.
                for nm in names:
                    tgt2 = mm.get(f"{dotted}.{nm}")
                    if tgt2 is not None and tgt2 != src:
                        self.edges_import.add((src, tgt2))

            # ---- calls: emitted only for globally unique names ----
            for nm in f.calls:
                tgt = defs.get(nm)
                if tgt is None:
                    continue            # not defined in this repo at all
                if tgt == AMB:
                    self._n_ambiguous_calls += 1
                    continue
                if tgt != src:
                    self.edges_call.add((src, tgt))

            # ---- attribute types: best effort, flagged off-able ----
            if self.attr_types_on:
                for a in f.self_attrs:
                    for tn in f.attr_types.get(a, ()):
                        tgt = defs.get(tn)
                        if tgt is not None and tgt != AMB and tgt != src:
                            self.edges_attr.add((src, tgt))

        self._finish_adj()

    def _finish_adj(self) -> None:
        """Undirected union of all three edge kinds, as adjacency lists.

        Undirected on purpose. The symptom is downstream of the cause, so a
        directed walk would have to go against the call edge; but a coordinator
        that reads a broken helper is equally worth surfacing. Direction here
        would encode a claim about where bugs live that is not true.
        """
        adj: List[Set[int]] = [set() for _ in self.rels]
        for a, b in (self.edges_import | self.edges_call | self.edges_attr):
            adj[a].add(b)
            adj[b].add(a)
        # Lists, not sets, for iteration speed; sorted so the dump is stable
        # and the cache key of a rebuilt graph does not churn.
        self.adj = [sorted(s) for s in adj]

    # ---- cache serialisation ---- #

    def _dump_resolved(self) -> bytes:
        blob = json.dumps({
            "rels": self.rels,
            "imp": sorted(self.edges_import),
            "call": sorted(self.edges_call),
            "attr": sorted(self.edges_attr),
            "n": [self._n_parse_fail, self._n_ambiguous_calls,
                  self._n_unique_defs, self._n_ambiguous_defs],
        }, separators=(",", ":")).encode()
        # ha_core-scale edge lists are a few MB of JSON; zlib takes that to a
        # fraction and the decompress is milliseconds against a build that is
        # seconds. UNMEASURED at full scale.
        return zlib.compress(blob, 6)

    def _load_resolved(self, blob: bytes) -> None:
        d = json.loads(zlib.decompress(blob).decode())
        # The signature key already guarantees the file set matches, so `rels`
        # is stored to assert that rather than to be trusted blindly -- a key
        # collision that silently reindexed every edge would be undebuggable.
        if d["rels"] != self.rels:
            raise ValueError("refgraph cache key collided; rebuild")
        self.edges_import = {(a, b) for a, b in d["imp"]}
        self.edges_call = {(a, b) for a, b in d["call"]}
        self.edges_attr = {(a, b) for a, b in d["attr"]}
        (self._n_parse_fail, self._n_ambiguous_calls,
         self._n_unique_defs, self._n_ambiguous_defs) = d["n"]
        self._finish_adj()

    # ---- query ---- #

    def boost(self, ranking: Sequence[Tuple[Any, float]], alpha: float = 0.5,
              hops: int = 2, top_seed: int = 25) -> List[Tuple[Any, float]]:
        """Re-rank `ranking` by adding graph-propagated mass. Drops nothing.

        `ranking` is [(unit, score)] best-first. The return is the same pairs,
        same length, re-sorted, with score = original + propagated.
        """
        if not ranking or hops <= 0 or alpha <= 0.0:
            return list(ranking)

        by_file: Dict[int, List[int]] = defaultdict(list)
        for idx, (u, _s) in enumerate(ranking):
            i = self.nid.get(_norm(getattr(u, "file", "") or ""))
            if i is not None:
                by_file[i].append(idx)

        # Seed mass is the MAX unit score in the file, not the sum. Summing
        # makes a 40-function module outrank a 3-function one for having more
        # surface to match on, which is the same file-length bias the retrieval
        # side already fights; the best evidence in a file is what says how
        # interesting the file is.
        seed: Dict[int, float] = {}
        for u, s in list(ranking)[:max(0, top_seed)]:
            i = self.nid.get(_norm(getattr(u, "file", "") or ""))
            if i is None or s <= 0:
                continue
            if s > seed.get(i, 0.0):
                seed[i] = s
        if not seed:
            return list(ranking)

        adj = self.adj
        acc: Dict[int, float] = defaultdict(float)
        cur = seed
        for _ in range(hops):
            nxt: Dict[int, float] = defaultdict(float)
            for n, m in cur.items():
                nbrs = adj[n]
                deg = len(nbrs)
                if not deg:
                    continue
                # 1/sqrt(deg) of the node being LEFT. Without it `const.py`,
                # which four figures of files import, hands every one of them
                # the same mass and the boost degenerates to "is this file near
                # a hub", i.e. it ranks the repo's index rather than the bug.
                share = alpha * m / math.sqrt(deg)
                if share < _EPS:
                    continue
                for nb in nbrs:
                    nxt[nb] += share
            if len(nxt) > _FRONTIER_CAP:
                items = sorted(nxt.items(), key=lambda kv: -kv[1])[:_FRONTIER_CAP]
                nxt = dict(items)
            for k, v in nxt.items():
                acc[k] += v
            cur = nxt
            if not cur:
                break

        out: List[Tuple[Any, float]] = list(ranking)
        for node, mass in acc.items():
            for idx in by_file.get(node, ()):
                u, s = out[idx]
                out[idx] = (u, s + mass)
        out.sort(key=lambda p: -p[1])
        return out

    def neighbours(self, rel_file: str) -> List[str]:
        """Adjacent files, for the doctor's why-did-this-move output."""
        i = self.nid.get(_norm(rel_file))
        return [self.rels[j] for j in self.adj[i]] if i is not None else []

    def stats(self) -> Dict[str, Any]:
        deg = [len(a) for a in self.adj]
        und = len(self.edges_import | self.edges_call | self.edges_attr)
        return {
            "files": len(self.rels),
            "unparseable_files": self._n_parse_fail,
            "missing_files": self._n_missing,
            "import_edges": len(self.edges_import),
            "call_edges": len(self.edges_call),
            "attr_edges": len(self.edges_attr),
            "edges_total_distinct": und,
            "call_sites_ambiguous": self._n_ambiguous_calls,
            "unique_defs": self._n_unique_defs,
            "ambiguous_defs": self._n_ambiguous_defs,
            "isolated_files": sum(1 for d in deg if d == 0),
            "max_degree": max(deg) if deg else 0,
            "avg_degree": (sum(deg) / len(deg)) if deg else 0.0,
            "cache": self.cache_state,
            "attr_types": self.attr_types_on,
        }


# --------------------------------------------------------------------------- #
# self test
# --------------------------------------------------------------------------- #

class _U:
    """Stand-in for code2english.Unit. Duck typing is the point -- importing
    the real one would make this module part of an import cycle with the file
    that calls it."""
    __slots__ = ("qname", "file", "line", "english", "context")

    def __init__(self, qname, file, line=1, english="", context=""):
        self.qname, self.file, self.line = qname, file, line
        self.english, self.context = english, context

    def __repr__(self):
        return f"<U {self.file}:{self.qname}>"


_FIXTURE = {
    "pkg/__init__.py": "",
    "pkg/const.py": "DOMAIN = 'x'\ndef shared_helper():\n    return 1\n",
    "pkg/coordinator.py": (
        "class ShellyRpcCoordinator:\n"
        "    def refresh(self):\n"
        "        return 2\n"
        "def uniquely_named_updater():\n"
        "    return 3\n"
        "def shared_helper():\n"          # 2nd definition -> ambiguous
        "    return 4\n"
    ),
    "pkg/binary_sensor.py": (
        "from pkg.coordinator import uniquely_named_updater\n"   # absolute
        "from pkg.const import shared_helper\n"
        "def is_on():\n"
        "    uniquely_named_updater()\n"
        "    shared_helper()\n"           # ambiguous -> must NOT make an edge
        "    return True\n"
    ),
    "pkg/entity.py": "from .const import DOMAIN\n",              # relative L1
    "pkg/sub/__init__.py": "",
    "pkg/sub/thing.py": (
        "from ..coordinator import uniquely_named_updater\n"     # relative L2
        "def go():\n"
        "    return uniquely_named_updater()\n"
    ),
    "pkg/light.py": (                     # attr-type edge, with NO import
        "class Light:\n"
        "    _coord: ShellyRpcCoordinator\n"
        "    def update(self):\n"
        "        self._coord.refresh()\n"
    ),
    "pkg/broken.py": "def oops(:\n    pass\n",                   # must be skipped
    "lonely.py": "def alone():\n    return 0\n",                 # no edges
}


def _write(root: str, tree: Dict[str, str]) -> List[str]:
    out = []
    for rel, src in tree.items():
        p = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(src)
        out.append(p)
    return out


def _selftest() -> int:
    import shutil
    import tempfile

    fails = []

    def check(name, cond, extra=""):
        print(f"{'PASS' if cond else 'FAIL'}  {name}"
              + (f"   {extra}" if extra and not cond else ""))
        if not cond:
            fails.append(name)

    root = tempfile.mkdtemp(prefix="c2e_graph_")
    try:
        files = _write(root, _FIXTURE)
        g = RefGraph(root, files)
        E = lambda a, b: (g.nid[a], g.nid[b])  # noqa: E731
        st = g.stats()

        check("absolute import edge",
              E("pkg/binary_sensor.py", "pkg/coordinator.py") in g.edges_import)
        check("relative import L1",
              E("pkg/entity.py", "pkg/const.py") in g.edges_import)
        check("relative import L2",
              E("pkg/sub/thing.py", "pkg/coordinator.py") in g.edges_import)
        check("unique call edge",
              E("pkg/binary_sensor.py", "pkg/coordinator.py") in g.edges_call)
        check("unique call edge across files",
              E("pkg/sub/thing.py", "pkg/coordinator.py") in g.edges_call)
        check("ambiguous name emits no call edge",
              E("pkg/binary_sensor.py", "pkg/const.py") not in g.edges_call)
        check("ambiguity is counted",
              st["call_sites_ambiguous"] >= 1, str(st))
        check("attribute-type edge",
              E("pkg/light.py", "pkg/coordinator.py") in g.edges_attr)
        check("syntax error file skipped not fatal",
              st["unparseable_files"] == 1, str(st["unparseable_files"]))
        check("lonely file is isolated",
              g.adj[g.nid["lonely.py"]] == [])

        g2 = RefGraph(root, files, attr_types=False)
        check("attr edges are flag-controlled", not g2.edges_attr)

        # --- propagation: 2 hops from the seed must gain, unconnected must not
        ranking = [
            (_U("is_on", "pkg/binary_sensor.py"), 10.0),
            (_U("go", "pkg/sub/thing.py"), 1.0),
            (_U("alone", "lonely.py"), 1.0),
            (_U("refresh", "pkg/coordinator.py"), 0.5),
        ]
        before = {u.file: s for u, s in ranking}
        after = {u.file: s for u, s in g.boost(ranking, alpha=0.5, hops=2,
                                               top_seed=1)}
        check("boost drops nothing", len(g.boost(ranking)) == len(ranking))
        check("1 hop from seed gains",
              after["pkg/coordinator.py"] > before["pkg/coordinator.py"] + 1e-9,
              f"{after['pkg/coordinator.py']}")
        check("2 hops from seed gains",
              after["pkg/sub/thing.py"] > before["pkg/sub/thing.py"] + 1e-9,
              f"{after['pkg/sub/thing.py']}")
        check("unconnected file does not gain",
              abs(after["lonely.py"] - before["lonely.py"]) < 1e-12,
              f"{after['lonely.py']}")
        check("2-hop unit overtakes an equal-scored unconnected one",
              after["pkg/sub/thing.py"] > after["lonely.py"])
        check("result stays sorted",
              [s for _u, s in g.boost(ranking)]
              == sorted([s for _u, s in g.boost(ranking)], reverse=True))
        check("hops=0 is identity",
              g.boost(ranking, hops=0) == list(ranking))

        # --- cache round trip and mtime invalidation
        dbp = os.path.join(root, ".cache", "graph.db")
        c1 = RefGraph(root, files, cache_db=dbp)
        check("first build is a cache miss", c1.cache_state == "miss")
        c2 = RefGraph(root, files, cache_db=dbp)
        check("second build is a cache hit", c2.cache_state == "hit")
        check("cache round-trips edges",
              (c2.edges_import, c2.edges_call, c2.edges_attr)
              == (c1.edges_import, c1.edges_call, c1.edges_attr))
        check("cache round-trips counters",
              c2.stats()["call_sites_ambiguous"]
              == c1.stats()["call_sites_ambiguous"])

        lonely = os.path.join(root, "lonely.py")
        with open(lonely, "w", encoding="utf-8") as fh:
            fh.write("from pkg.const import DOMAIN\ndef alone():\n    return 0\n")
        # Force the stat to differ even on a coarse-granularity filesystem;
        # a same-second rewrite of the same length is exactly the case that
        # makes an mtime+size key look sound and silently serve stale edges.
        os.utime(lonely, (0, 0))
        c3 = RefGraph(root, files, cache_db=dbp)
        check("changed file invalidates the cache", c3.cache_state == "miss")
        check("rebuild sees the new edge",
              (c3.nid["lonely.py"], c3.nid["pkg/const.py"]) in c3.edges_import)
        c4 = RefGraph(root, files, cache_db=dbp)
        check("rebuilt cache hits again", c4.cache_state == "hit")

        # --- a file set change alone must invalidate
        c5 = RefGraph(root, [f for f in files if not f.endswith("lonely.py")],
                      cache_db=dbp)
        check("file-set change invalidates", c5.cache_state == "miss")
        check("dropped file is gone", "lonely.py" not in c5.nid)

        print("\nedge counts on the synthetic repo:")
        for k, v in sorted(RefGraph(root, files).stats().items()):
            print(f"  {k:24} {v}")
    finally:
        shutil.rmtree(root, ignore_errors=True)

    print("\n" + ("ALL PASS" if not fails else f"{len(fails)} FAILED: {fails}"))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(_selftest())
