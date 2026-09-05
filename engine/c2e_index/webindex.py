"""Read an AEVEIDX1 index. mmap + struct, no compiled extension, no deps.

WHY MMAP RATHER THAN LOAD
Loading the index into Python objects is the thing this replaces: 2,621 MB
live for 751 files against 25 MB pickled. Here nothing is materialised on
open. A posting list is a `memoryview` onto the mapped file, so the OS pages
in what a query touches and evicts the rest under pressure -- the resident
cost is the working set, not the corpus.

  cc/ (751 files, 24,186 tokens, 147,110 lines)
      python dicts   2,621 MB live
      this file        10.6 MB on disk, ~1 MB resident for a typical query

WHAT THE ACCESSORS PRESERVE
`post`, `lindex`, `lines`, `vocab` and `df` behave as the Python index's did
-- `idx.post["shuffle"]`, `idx.lines[42]` -- so a caller does not care which
side it is talking to. `post` is COMPUTED from `lindex` and `lines` rather
than stored: it was the largest structure in the Python index (2.72 million
tuples) and it is one indirection away from data already present.
"""
import mmap
import os
import struct
from bisect import bisect_left

MAGIC = b"AEVEIDX1"
#: THE SECTION LIST, AND THE ONLY PLACE THE COUNT IS WRITTEN DOWN.
#:
#: This said 17 while the writer wrote 21 (`format.rs: N_SECTIONS`). Nothing
#: raised: at 17 the header is 4 slots short, so `n_files`/`n_tokens`/`n_lines`
#: were read out of slots 17/18/19 -- which are real section offsets -- and
#: every section offset came from the wrong slot and pointed past the end of
#: the file. A wrong index does not error, it returns plausible wrong numbers.
#:
#: So the count is DERIVED from the list. Adding a section is one line here and
#: the two numbers cannot disagree again. Keep this in the writer's order.
_SECTIONS = (
    "FILES", "TOKENS", "LINES", "LINETOK", "POST", "TF", "DF",
    "CLASS", "CTXTOK", "SWAPCTX", "OMITCTX", "NUMCTX", "NUMVAL",
    "PSCOPE", "SCOPE", "CONTAINS", "WHOLE", "LINEKIND", "LINENUM",
    "TOKFLAG", "TOK2CTX",
)
(_S_FILES, _S_TOKENS, _S_LINES, _S_LINETOK, _S_POST, _S_TF, _S_DF,
 _S_CLASS, _S_CTXTOK, _S_SWAPCTX, _S_OMITCTX, _S_NUMCTX, _S_NUMVAL,
 _S_PSCOPE, _S_SCOPE, _S_CONTAINS, _S_WHOLE, _S_LINEKIND, _S_LINENUM,
 _S_TOKFLAG, _S_TOK2CTX) = range(len(_SECTIONS))
_NSEC = len(_SECTIONS)
#: TWO DIFFERENT THINGS WERE BOTH CALLED `GAP`.
#:
#: On disk the omitted slot of a context key is the u32 0xFFFFFFFF. In
#: `c2e_web` it is the STRING "\u2205", and that is what every caller compares
#: against, because that is what the Python table holds. This reader returned
#: the raw integer, so `ix.omitctx[k]` and `web.omitctx[k]` disagreed on 572 of
#: 604 keys in a 30-file corpus -- same counts, different key spelling, no
#: error. A drop-in reader has to speak the caller's vocabulary.
GAP_ID = 0xFFFFFFFF          #: the on-disk sentinel
GAP = "\u2205"               #: `c2e_web.GAP` -- what callers see


class _Strings:
    """count + (count+1) u32 offsets + blob, read in place."""

    __slots__ = ("mv", "n", "off", "base")

    def __init__(self, mv, at):
        while at % 8:
            at += 1
        self.n = struct.unpack_from("<I", mv, at)[0]
        self.off = at + 4
        self.base = self.off + 4 * (self.n + 1)
        self.mv = mv

    def __len__(self):
        return self.n

    def __getitem__(self, i):
        if i < 0:
            i += self.n
        if not 0 <= i < self.n:
            raise IndexError(i)
        a, b = struct.unpack_from("<II", self.mv, self.off + 4 * i)
        return bytes(self.mv[self.base + a:self.base + b]).decode("utf-8", "replace")

    def raw(self, i):
        a, b = struct.unpack_from("<II", self.mv, self.off + 4 * i)
        return bytes(self.mv[self.base + a:self.base + b])

    def find(self, s):
        """-> id, or -1. The blob is sorted, so this is a binary search and
        the reader never builds a dict of its own."""
        if isinstance(s, str):
            s = s.encode("utf-8")
        lo, hi = 0, self.n
        while lo < hi:
            mid = (lo + hi) // 2
            if self.raw(mid) < s:
                lo = mid + 1
            else:
                hi = mid
        if lo < self.n and self.raw(lo) == s:
            return lo
        return -1


class _U32:
    """A u32 array at a fixed offset, sliced without copying."""

    __slots__ = ("mv", "at", "n")

    def __init__(self, mv, at, n):
        self.mv, self.at, self.n = mv, at, n

    def __len__(self):
        return self.n

    def __getitem__(self, i):
        if isinstance(i, slice):
            a, b, _ = i.indices(self.n)
            return memoryview(self.mv)[self.at + 4 * a:self.at + 4 * b].cast("I")
        if i < 0:
            i += self.n
        return struct.unpack_from("<I", self.mv, self.at + 4 * i)[0]


class _ByToken:
    def __init__(self, idx, fn):
        self._i, self._fn = idx, fn

    def __getitem__(self, tok):
        t = self._i.toks.find(tok) if isinstance(tok, (str, bytes)) else tok
        return self._fn(t)

    def get(self, tok, default=None):
        t = self._i.toks.find(tok) if isinstance(tok, (str, bytes)) else tok
        return default if t < 0 else self._fn(t)

    def __contains__(self, tok):
        return self._i.toks.find(tok) >= 0

    def __len__(self):
        return self._i.n_tokens

    def __iter__(self):
        for i in range(self._i.n_tokens):
            yield self._i.toks[i]


class _SMap:
    """string -> set of u32, read in place. Values are decoded by `vals`:
    file indices stay integers, name-valued maps resolve through a table."""

    def __init__(self, idx, at, vals=None):
        mv = idx.mm
        self.keys_t = _Strings(mv, at)
        #: The blob's length is the LAST offset, at `off + 4*n` -- reading a
        #: pair from there walks off the end of the offset array and returns
        #: the first bytes of the blob as a length.
        end = self.keys_t.base + struct.unpack_from(
            "<I", mv, self.keys_t.off + 4 * self.keys_t.n)[0]
        end += (-end) % 8
        self.n = self.keys_t.n
        self._offs = _U32(mv, end, self.n + 1)
        self._vals = _U32(mv, end + 4 * (self.n + 1), self._offs[self.n])
        self._vt = vals

    def __getitem__(self, k):
        i = self.keys_t.find(k)
        if i < 0:
            return set()
        a, b = self._offs[i], self._offs[i + 1]
        if self._vt is None:
            return {self._vals[j] for j in range(a, b)}
        return {self._vt[self._vals[j]] for j in range(a, b)}

    def get(self, k, default=None):
        v = self[k]
        return v if v else (set() if default is None else default)

    def __contains__(self, k):
        return self.keys_t.find(k) >= 0

    def __len__(self):
        #: A KEY WITH NO VALUES IS NOT A KEY. `contains` shares one string
        #: table with the names it points AT, so every child of a container
        #: also gets a slot; only the ones that contain something are real.
        return sum(1 for i in range(self.n)
                   if self._offs[i] != self._offs[i + 1])

    def items(self):
        for k in self.keys():
            yield k, self[k]

    def values(self):
        for k in self.keys():
            yield self[k]

    def __iter__(self):
        return self.keys()

    def __setitem__(self, k, v):
        raise TypeError("the index is read-only; rebuild the .bin instead")

    def pop(self, *a, **k):
        raise TypeError("the index is read-only; rebuild the .bin instead")

    def keys(self):
        for i in range(self.n):
            if self._offs[i] != self._offs[i + 1]:
                yield self.keys_t[i]


class _Ctx:
    """A context table: (left, right) -> {token: count}.

    Keys are looked up by TEXT, so a caller writes `idx.swapctx[("=", ";")]`
    exactly as it wrote it against the Python dict. The wildcard is the plain
    string "*" and the end of a line is "$", matching the builder.
    """

    def __init__(self, idx, at, vals):
        mv = idx.mm
        at += (-at) % 8
        self.idx, self.vals = idx, vals
        self.n = struct.unpack_from("<I", mv, at)[0]
        self._keys = _U32(mv, at + 4, self.n * 2)
        self._offs = _U32(mv, at + 4 + 8 * self.n, self.n + 1)
        nent = self._offs[self.n]
        self._ents = _U32(mv, at + 4 + 8 * self.n + 4 * (self.n + 1), nent * 2)

    def _find(self, l, r):
        lo, hi = 0, self.n
        while lo < hi:
            mid = (lo + hi) // 2
            k = (self._keys[2 * mid], self._keys[2 * mid + 1])
            if k < (l, r):
                lo = mid + 1
            else:
                hi = mid
        if lo < self.n and (self._keys[2 * lo], self._keys[2 * lo + 1]) == (l, r):
            return lo
        return -1

    def __getitem__(self, key):
        l = self.idx.ctxtok.find(key[0])
        r = self.idx.ctxtok.find(key[1])
        if l < 0 or r < 0:
            return {}
        i = self._find(l, r)
        if i < 0:
            return {}
        a, b = self._offs[i], self._offs[i + 1]
        out = {}
        for j in range(a, b):
            t, c = self._ents[2 * j], self._ents[2 * j + 1]
            out[GAP if t == GAP_ID else self.vals[t]] = c
        return out

    def get(self, key, default=None):
        #: DICT SEMANTICS, NOT `__getitem__`'s.
        #:
        #: `oddity_parts` does `ctx = self.omitctx.get((l, r))` and
        #: `self.swapctx.get((l, r)) or {}` -- the query path, on every
        #: swappable position of every scored line. Without this the Python
        #: scorer raises AttributeError the moment it runs against an
        #: index-backed web, which is exactly when it runs: as the FALLBACK,
        #: after the Rust path has already failed. One failure became two,
        #: and the second one is the one you see.
        if key not in self:
            return default
        return self[key]

    def items(self):
        for k in self.keys():
            yield k, self[k]

    def values(self):
        for k in self.keys():
            yield self[k]

    def __iter__(self):
        return self.keys()

    def __setitem__(self, k, v):
        raise TypeError("the index is read-only; rebuild the .bin instead")

    def pop(self, *a, **k):
        raise TypeError("the index is read-only; rebuild the .bin instead")

    def __contains__(self, key):
        l = self.idx.ctxtok.find(key[0])
        r = self.idx.ctxtok.find(key[1])
        return l >= 0 and r >= 0 and self._find(l, r) >= 0

    def __len__(self):
        return self.n

    def keys(self):
        for i in range(self.n):
            yield (self.idx.ctxtok[self._keys[2 * i]],
                   self.idx.ctxtok[self._keys[2 * i + 1]])


class Index:
    def __init__(self, path):
        self.path = path
        self._f = open(path, "rb")
        self.mm = mmap.mmap(self._f.fileno(), 0, access=mmap.ACCESS_READ)
        mv = self.mm
        if mv[:8] != MAGIC:
            raise ValueError("not an AEVEIDX1 index: %s" % path)
        sec = struct.unpack_from("<%dQ" % _NSEC, mv, 8)
        self.n_files, self.n_tokens, self.n_lines = struct.unpack_from(
            "<3Q", mv, 8 + 8 * _NSEC)
        self.files = _Strings(mv, sec[_S_FILES])
        self.toks = _Strings(mv, sec[_S_TOKENS])

        at = sec[_S_LINES]
        at += (-at) % 8
        n = self.n_lines
        self._lfile = _U32(mv, at, n)
        self._lno = _U32(mv, at + 4 * n, n)
        self._ltok = _U32(mv, at + 8 * n, n + 1)

        at = sec[_S_LINETOK]
        at += (-at) % 8
        self._ntok_total = struct.unpack_from("<I", mv, at)[0]
        self._linetok = _U32(mv, at + 4, self._ntok_total)

        at = sec[_S_POST]
        at += (-at) % 8
        self._poff = _U32(mv, at, self.n_tokens + 1)
        self._plines = _U32(mv, at + 4 * (self.n_tokens + 1),
                            self._poff[self.n_tokens])

        at = sec[_S_TF]
        at += (-at) % 8
        self._tf = _U32(mv, at, self.n_tokens)
        at = sec[_S_DF]
        at += (-at) % 8
        self._df = _U32(mv, at, self.n_tokens)

        at = sec[_S_CLASS]
        at += (-at) % 8
        self._cls_at = at
        wat = at + self.n_tokens
        wat += (-wat) % 8
        self._w_at = wat

        self.ctxtok = _Strings(mv, sec[_S_CTXTOK])
        self.numval = _Strings(mv, sec[_S_NUMVAL])
        self.swapctx = _Ctx(self, sec[_S_SWAPCTX], self.toks)
        self.omitctx = _Ctx(self, sec[_S_OMITCTX], self.toks)
        self.numctx = _Ctx(self, sec[_S_NUMCTX], self.numval)

        self.pscope = _SMap(self, sec[_S_PSCOPE])
        self.scope_files = _SMap(self, sec[_S_SCOPE])
        self._decl = _Strings(mv, sec[_S_CONTAINS])
        self.contains = _SMap(self, sec[_S_CONTAINS], self._decl)
        self.whole = _SMap(self, sec[_S_WHOLE], self.toks)

        #: TOKFLAG -- bit0 swappable, bit1 omittable, bit2 kw_ident.
        #:
        #: `kw_ident` is DERIVED at build time (an omittable token used where
        #: only a name can go, three times or more) and CANNOT be recomputed
        #: from the index alone, which is why the builder stores it. The
        #: reader was not reading it back, so a `Web` backed by this index had
        #: an empty `kw_ident` and `oddity`'s second question silently changed
        #: answer.
        _fa = sec[_S_TOKFLAG]
        _fa += (-_fa) % 8
        self._flag_at = _fa

        self.tok_class = _ByToken(self, self._class)
        self.tokflag = _ByToken(self, self._flag)
        self.tok_weight = _ByToken(self, self._weight)
        self.lindex = _ByToken(self, self._lindex)
        self.post = _ByToken(self, self._post)
        self.vocab = _ByToken(self, lambda t: 0 if t < 0 else self._tf[t])
        self.df = _ByToken(self, lambda t: 0 if t < 0 else self._df[t])

    # ---- per token -------------------------------------------------------
    def _lindex(self, t):
        if t < 0:
            return []
        a, b = self._poff[t], self._poff[t + 1]
        return self._plines[a:b]

    def _post(self, t):
        #: DERIVED, NOT STORED. See the module docstring.
        return [(self._lfile[i], self._lno[i]) for i in self._lindex(t)]

    #: CLASS AND WEIGHT COME OUT OF THE INDEX, not out of the grammar. That
    #: is what lets a scorer run with no `.scm` rules loaded at all.
    CLASSES = ("punct", "short", "lit", "keyword", "ident", "op")

    def _flag(self, t):
        return 0 if t < 0 else self.mm[self._flag_at + t]

    def is_swappable(self, t):
        return bool(self.tokflag[t] & 1)

    def is_omittable(self, t):
        return bool(self.tokflag[t] & 2)

    def is_kw_ident(self, t):
        return bool(self.tokflag[t] & 4)

    def kw_idents(self):
        """Every token carrying the kw_ident bit."""
        return {self.toks[i] for i in range(self.toks.n)
                if self.mm[self._flag_at + i] & 4}

    def _class(self, t):
        if t < 0:
            return "ident"
        return self.CLASSES[self.mm[self._cls_at + t]]

    def _weight(self, t):
        if t < 0:
            return 0.0
        return struct.unpack_from("<d", self.mm, self._w_at + 8 * t)[0]

    # ---- per line --------------------------------------------------------
    def line(self, i):
        a, b = self._ltok[i], self._ltok[i + 1]
        toks = tuple(self.toks[t] for t in self._linetok[a:b])
        return (self._lfile[i], self._lno[i], toks)

    def line_file(self, i):
        return self._lfile[i]

    def line_no(self, i):
        return self._lno[i]

    @property
    def lines(self):
        return _Lines(self)

    def close(self):
        self.mm.close()
        self._f.close()


class _Lines:
    def __init__(self, idx):
        self._i = idx

    def __len__(self):
        return self._i.n_lines

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [self._i.line(j) for j in range(*i.indices(self._i.n_lines))]
        if i < 0:
            i += self._i.n_lines
        return self._i.line(i)

    def __iter__(self):
        for i in range(self._i.n_lines):
            yield self._i.line(i)


def open_index(path):
    return Index(path)
