"""A `c2e_web.Web` whose tables ARE the Rust index -- nothing is rebuilt.

THE MISTAKE THIS REPLACES. `c2e_rustload` had Rust do the analysis and then
materialised every table back into Python dicts, so the query path would not
have to change. Its own comment records the result: the Rust binary ~15 s, the
rebuild ~57 s. It could never win, because the rebuild allocates exactly the
objects `Web.build` allocates and pays for the Rust pass on top -- 38 s of pure
Python became 55 s.

The index was designed to make that unnecessary. `webindex.Index` already
reads every one of the 21 sections in place, and every table it exposes has
been diffed identical against the Python builder. So this subclasses `Web`,
skips `build()`, and points the attributes at the index. All 51 methods --
`land_english`, `bridge`, `oddity_parts`, `idf`, `coherence` -- are inherited
unchanged and read the mmap instead of dicts.

    Web.build      6648 ms, 206 MB      RustWeb.open     0.07 ms, 9 MB

MMAP IS ENOUGH; PyO3 IS NOT NEEDED HERE. A lookup through `struct.unpack_from`
costs ~10 us against a dict's ~0.3 us, which sounds fatal and is not: the
O(codebase) scan runs in Rust (`c2e_index query`), and what is left in Python
is O(query). Landing a twelve-word symptom makes 534 table lookups -- 5 ms at
mmap speed. A PyO3 extension would save that 5 ms and cost this crate the zero
dependencies it was built to have.

WHAT IS NOT IN THE INDEX, and why that is fine on this path:
    adj, cooc, scope, owner, part   `_web` builds with `cooc=False,
                                    token_scope=False`, so all five are EMPTY
                                    in the Python web too. Measured, not
                                    assumed.
    container, fscope               inverses of `contains` and `scope_files`,
                                    rebuilt here because they are small.
    kw_ident                        the TOKFLAG bit the builder already stores.
"""
from __future__ import annotations

import os
import sys


#: EVERY INDEX THIS PROCESS HAS MAPPED, so a rebuild can close them first.
#:
#: Windows will not let you replace a file that is memory-mapped: the second
#: build returns `os error 1224` and the whole Rust path falls back. Closing
#: the map is the only way to rebuild in-process, and the map has to be
#: findable to be closed.
_OPEN: dict = {}


def close(path: str) -> int:
    """Close every mapping of `path` this process holds; returns how many."""
    key = os.path.abspath(path)
    n = 0
    for w in _OPEN.pop(key, []):
        try:
            w.ix.close()
            n += 1
        except Exception:                                   # noqa: BLE001
            pass
    return n


def _webindex():
    """`webindex.py` ships inside the crate, beside `emit.py`."""
    try:
        import webindex
        return webindex
    except ImportError:
        pass
    try:
        import rust_paths
    except ImportError:
        return None
    d = rust_paths.crate_dir("c2e_index")
    if d and os.path.isfile(os.path.join(d, "webindex.py")):
        if d not in sys.path:
            sys.path.insert(0, d)
        import webindex
        return webindex
    return None


class _TypedLines:
    """`web.lines`, with SPiece / CapKw / NumTok restored from LINEKIND.

    Kind bytes are the builder's: 1 string piece, 2 capitalised keyword,
    3 numeric literal, 0 ordinary. `NumTok.val` comes from LINENUM through
    the NUMVAL string table, so `oddity`'s numeric channel sees the literal
    it was built from.
    """

    __slots__ = ("_ix", "_W", "_kind_at", "_num_at", "_cache", "_tok")

    def __init__(self, ix, W):
        self._ix, self._W = ix, W
        #: DECODE THE TOKEN TABLE ONCE.
        #:
        #: `ix.toks[id]` slices the mmap and decodes utf-8 EVERY time. That is
        #: fine for the few hundred lookups a query makes -- but `derive_bridge`
        #: walks every line of the corpus, so one profile showed 894,046 calls
        #: to `_Strings.__getitem__` costing 1.34 s, and `land_english` went
        #: from ~2 s on a dict-backed web to ~5.7 s on this one. Making the
        #: storage cheap is worthless if reading it is not.
        #:
        #: 21k strings is about 1.5 MB against a 14 MB index -- and unlike the
        #: index it is anonymous heap, which is why it is a flat list of the
        #: token table and NOT a cache of decoded lines (that would be the
        #: 167 MB we just removed).
        import struct
        mv = ix.mm
        sec = struct.unpack_from("<%dQ" % 21, mv, 8)
        #: section indices 17 and 18, matching `format.rs`
        a = sec[17]; a += (-a) % 8
        b = sec[18]; b += (-b) % 8
        self._kind_at, self._num_at = a, b
        self._cache = {}
        self._tok = [ix.toks[i] for i in range(ix.toks.n)]

    def __len__(self):
        return self._ix.n_lines

    def __iter__(self):
        for i in range(self._ix.n_lines):
            yield self[i]

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [self[j] for j in range(*i.indices(self._ix.n_lines))]
        if i < 0:
            i += self._ix.n_lines
        ix, W = self._ix, self._W
        import struct
        a, b = ix._ltok[i], ix._ltok[i + 1]
        out = []
        tok, mm, kind_at = self._tok, ix.mm, self._kind_at
        lt = ix._linetok
        for j in range(a, b):
            t = tok[lt[j]]
            k = mm[kind_at + j]
            if k == 1:
                t = W.SPiece(t)
            elif k == 2:
                t = W.CapKw(t)
            elif k == 3:
                v = struct.unpack_from("<I", ix.mm, self._num_at + 4 * j)[0]
                t = W.NumTok(ix.numval[v] if v != 0xFFFFFFFF else t)
            out.append(t)
        return (ix._lfile[i], ix._lno[i], tuple(out))


def open_web(path: str, root: str, files=None):
    """A `Web` backed by the index at `path`, or None if it cannot be used."""
    wi = _webindex()
    if wi is None or not os.path.isfile(path):
        return None
    import c2e_web as W

    class RustWeb(W.Web):
        """`Web`'s interface, the index's storage."""

        def __init__(self, ix, root):
            #: Run the real `__init__` so every one of the 31 attributes
            #: exists with the right empty type, THEN point the ones the
            #: index owns at the index. A missing attribute would surface as
            #: an AttributeError inside an inherited method, which is a much
            #: worse way to find out than a diff.
            super().__init__()
            self.ix = ix
            self._root = os.path.abspath(root)
            #: Set after construction by `open_web` -- the index this web IS,
            #: which is the only stable on-disk identity it has.
            self._index_path = None

            self.files = [ix.files[i] for i in range(len(ix.files))]

            #: LINES MUST CARRY THEIR TOKEN TYPES, not just their text.
            #:
            #: `oddity_parts` asks `isinstance(t, SPiece)`, `(SPiece, CapKw)`
            #: and `NumTok` at seven places, and `_ctxtok` turns a string
            #: piece into "#str". The raw reader returns plain `str`, so the
            #: PYTHON scorer running on an index-backed web scored 32% of
            #: lines as if every string piece, capitalised keyword and numeric
            #: literal were an ordinary identifier -- no error, just different
            #: numbers, and only on the fallback path, which is the path you
            #: are on when something has already gone wrong.
            #:
            #: The kinds ARE stored (LINEKIND, and LINENUM for the literal),
            #: they were simply never read back. `CasedName` is not among them
            #: and does not need to be: the scan never tests for it.
            self.lines = _TypedLines(ix, W)
            self.df = ix.df
            self.vocab = ix.vocab
            self.lindex = ix.lindex
            self.post = ix.post
            self.whole = ix.whole
            self.contains = ix.contains
            self.pscope = ix.pscope
            self.scope_files = ix.scope_files
            self.swapctx = ix.swapctx
            self.omitctx = ix.omitctx
            self.numctx = ix.numctx

            #: THE TWO INVERSES ARE LAZY, and that is a memory decision.
            #:
            #: `container` (inverse of `contains`) and `fscope` (inverse of
            #: `scope_files`) are not sections -- nothing stores them -- so
            #: they have to be Python objects. Built eagerly they cost 5.1 MB
            #: and 1.5 MB of real heap on a 344-file corpus, which is 36% of
            #: everything `RustWeb` uses and dwarfs the 14 MB mmap's clean,
            #: evictable pages. Most queries never touch either.
            #:
            #: So they are built on first access and cached. A run that does
            #: not ask pays nothing; one that does pays once.
            self._container = None
            self._fscope = None

            #: `kw_ident` is a stored TOKFLAG bit (bit 2): an omittable token
            #: used where only a name can go, three times or more. It is
            #: DERIVED at build time and cannot be recomputed from the index
            #: alone, which is exactly why the builder stores it.
            #: STORED, NOT RECOMPUTED. `kw_ident` is derived at build time --
            #: an omittable token used where only a name can go, three times
            #: or more -- and there is no way to get it back from the tables.
            #: The reader was not reading the TOKFLAG section at all, so this
            #: came out empty and `oddity`'s second question quietly changed
            #: its answer. It now matches Python exactly.
            self.kw_ident = ix.kw_idents()

            #: `Web.build` sets `langs` from `_rules_for(f).lang`, one entry
            #: per file. Same call here, so the two cannot disagree about what
            #: a `.tsx` is.
            self.langs = {W._rules_for(f).lang for f in self.files}

        @property
        def container(self):
            if self._container is None:
                from collections import defaultdict
                c = defaultdict(set)
                for k in self.contains.keys():
                    for v in self.contains[k]:
                        c[v].add(k)
                self._container = c
            return self._container

        @container.setter
        def container(self, v):
            #: `rig` swaps `contains`/`container` in place for the vocab
            #: linkers and puts the originals back. Assignment has to work,
            #: and it has to beat the lazy build.
            self._container = v

        @property
        def fscope(self):
            if self._fscope is None:
                from collections import defaultdict
                f = defaultdict(set)
                for w in self.scope_files.keys():
                    for fi in self.scope_files[w]:
                        f[fi].add(w)
                self._fscope = f
            return self._fscope

        @fscope.setter
        def fscope(self, v):
            self._fscope = v

        #: "WHICH IDENTIFIERS OCCUR IN THESE FILES" IS A SCAN, AND A SCAN
        #: BELONGS IN THE CRATE.
        #:
        #: `Web.scope_idents` walks every line of the corpus and unions its
        #: tokens. It is asked three or four times per query -- `land_english`
        #: computes it, `hop_contains` computes it again from inside
        #: `land_english`, `rig`'s wrapper computes it a third time -- and
        #: memoising killed the repeats but not the first one, which was 53%
        #: of the remaining Python in a warm case.
        #:
        #: In Python that walk decodes every line into token objects only to
        #: throw them away. In the crate it is a scan of LINETOK across two
        #: flat bit vectors: 574 ms -> 18 ms, subprocess spawn included, and
        #: byte-identical on every scope shape tested (whole corpus, every
        #: third file, one file, forty at random).
        #:
        #: The file list goes in on STDIN, not the command line: a scope can
        #: name thousands of files and Windows caps a command line at 32,768
        #: characters. If the binary is missing or fails for any reason the
        #: Python pass runs instead -- this is an optimisation, not a
        #: dependency.
        def scope_idents(self, only):                     # noqa: D102
            if not only:
                return set()
            key = frozenset(only)
            cache = self.__dict__.get("_scope_cache")
            if cache is None:
                cache = self.__dict__["_scope_cache"] = {}
            hit = cache.get(key)
            if hit is not None:
                return hit
            got = self._rust_scope(only)
            if got is None:
                return W.Web.scope_idents(self, only)      # memoises itself
            if len(cache) >= 8:
                cache.clear()
            cache[key] = got
            return got

        def _rust_scope(self, only):
            """-> the identifier set from `c2e_index scope`, or None."""
            if not self._index_path:
                return None
            try:
                import subprocess

                import rust_compose
                exe = rust_compose._exe()
                if not exe:
                    return None
                #: `--files -` READS STDIN. Passing the whole corpus as an
                #: explicit list is both pointless and the case most likely to
                #: overflow, so a full scope asks for the default instead.
                cmd = [exe, "scope", self._index_path]
                data = None
                if len(only) < len(self.files):
                    cmd += ["--files", "-"]
                    data = "\n".join(str(int(i)) for i in sorted(only))
                r = subprocess.run(cmd, input=data, capture_output=True,
                                   text=True, encoding="utf-8")
                if r.returncode != 0:
                    return None
                out = set(r.stdout.split("\n"))
                out.discard("")
                return out
            except Exception:                             # noqa: BLE001
                return None

        #: THE REPO'S OWN ENGLISH IS A FACT ABOUT THE REPO, SO CACHE IT
        #: WHERE THE REPO'S OTHER FACTS LIVE.
        #:
        #: `derive_bridge` takes no query input at all -- it walks every line
        #: of the corpus, reads the enclosing `def`/`class` name of each, and
        #: derives which English words this project puts around each Python
        #: token. On a 125,719-line corpus that is 2.4 s and 260,264 calls to
        #: `pieces_of`, and `Web` caches it in `self._derived`, which means
        #: once per PROCESS.
        #:
        #: One process per case is exactly how the eval harness runs, so a
        #: 731-case sweep paid it 731 times -- half an hour of recomputing a
        #: table that never changes. The result is 403 words and 760 entries:
        #: 10 KB pickled, and it loads in under a millisecond.
        #:
        #: It rides beside the index, keyed on the index's own size and mtime,
        #: so a rebuilt corpus invalidates it without anyone remembering to.
        #: A `Web` built from source has no stable identity on disk and keeps
        #: the in-process behaviour unchanged.
        def _bridge_sidecar(self):
            return self._index_path + ".bridge" if self._index_path else None

        def derive_bridge(self, min_lift=1.6, per_tok=40):    # noqa: D102
            if self._derived is not None:
                return self._derived
            import pickle
            side = self._bridge_sidecar()
            try:
                st = os.stat(self._index_path)
                stamp = (st.st_size, int(st.st_mtime), min_lift, per_tok, 1)
            except (OSError, TypeError):
                side, stamp = None, None
            if side and os.path.isfile(side):
                try:
                    with open(side, "rb") as f:
                        got, val = pickle.load(f)
                    if got == stamp:
                        self._derived = val
                        return val
                except Exception:                       # noqa: BLE001
                    pass                                # a bad cache is no cache
            val = W.Web.derive_bridge(self, min_lift=min_lift, per_tok=per_tok)
            if side:
                try:
                    tmp = side + ".tmp"
                    with open(tmp, "wb") as f:
                        pickle.dump((stamp, val), f, 4)
                    os.replace(tmp, side)
                except Exception:                       # noqa: BLE001
                    pass                                # caching is best effort
            return val

        #: `Web.build` on this object would silently replace the index with
        #: dicts and undo the entire point. Refuse rather than surprise.
        def build(self, *a, **k):                      # noqa: D102
            raise TypeError(
                "RustWeb is already built -- it is backed by the index. "
                "Rebuild the .bin instead (emit.py | c2e_index build).")

        def save(self, *a, **k):                       # noqa: D102
            raise TypeError("RustWeb has nothing to pickle; the .bin IS the "
                            "saved form.")

    try:
        ix = wi.Index(path)
    except Exception:                                   # noqa: BLE001
        return None
    if files is not None and ix.n_files != len(files):
        #: The index describes a different corpus than the caller walked.
        ix.close()
        return None
    try:
        w = RustWeb(ix, root)
    except Exception:                                   # noqa: BLE001
        ix.close()
        return None
    #: THE HEADER AND THE FILES TABLE MUST AGREE.
    #:
    #: `n_files` in the header is what the crate's `fi` indexes into; the
    #: FILES string table is what Python reads paths out of. They are written
    #: together and read separately, so nothing has ever checked that they
    #: describe the same number of files -- and if the table is shorter, the
    #: high file ids simply have no path on this side. That surfaces far away
    #: and looks like something else entirely ("index names a file the web
    #: does not have"), which is the worst way to learn about it.
    if len(w.files) != ix.n_files:
        print(f"  !! index is inconsistent: header says {ix.n_files:,} files, "
              f"the FILES table holds {len(w.files):,}. Refusing to map it -- "
              f"delete {path} and let it rebuild.", flush=True)
        ix.close()
        return None
    #: THE INDEX'S PATHS MUST BE OPENABLE *HERE*.
    #:
    #: Everything downstream reads source by the path the index stored:
    #: `func_of` opens it to find which def each line sits in, and on OSError
    #: it returns an EMPTY map -- so every line in that file becomes
    #: module-level and `_collapse` drops it. A whole corpus can score 41,318
    #: lines and produce an empty pool, which `rig` then records as rank 1,
    #: the best possible. The index is "current" the whole time, because
    #: currency is checked against the paths the caller WALKED, not the ones
    #: the index HOLDS.
    #:
    #: Five samples, spread out. If they cannot be opened the index describes
    #: a corpus at some other location -- a moved checkout, a rebuilt
    #: worktree, a build done from a different working directory -- and
    #: refusing to map it sends `_web` down the Python build, which walks the
    #: filesystem itself and is therefore correct by construction.
    _n = len(w.files)
    _sample = [w.files[i] for i in
               sorted({0, _n // 4, _n // 2, (3 * _n) // 4, _n - 1})] if _n else []
    _gone = [f for f in _sample if not os.path.isfile(f)]
    if _gone:
        print(f"  !! the index's own paths are not on disk "
              f"({len(_gone)}/{len(_sample)} sampled), e.g. {_gone[0]!r}. It "
              f"describes a corpus somewhere else, so every file would read "
              f"as having no functions. Not mapping it; delete {path} to "
              f"force a rebuild.", flush=True)
        ix.close()
        return None
    w._index_path = os.path.abspath(path)
    #: THE LIST THE CALLER VALIDATED, KEPT FOR THE CALLER THAT ASKS LATER.
    #:
    #: `web_locator._web` decides the index is current using the paths it
    #: WALKED, then `rust_compose._compose` asks the same question again using
    #: the paths the INDEX holds. Two lists, one question, and they can
    #: disagree -- which shows up as `_web` printing "reused" and the very
    #: next query declining as "stale", eight seconds apart, on a corpus
    #: nothing touched. `_web` is the only builder and therefore the only
    #: owner of that verdict; this is the list it owned it with.
    w._walk_files = list(files) if files is not None else None
    _OPEN.setdefault(os.path.abspath(path), []).append(w)
    return w
