"""ConceptNet as a flat, mmap-able file -- built once, mapped in microseconds.

WHY NOT JUST PICKLE IT. A pickle IS the pre-converted form, and it is still
the wrong one: `pickle.load` rebuilds every dict, every string and every float
as a Python object. Measured on the real conceptnet-en.csv.gz -- 673,643 terms
and 3,461,240 edges -- that is 2.9 s and 552 MB IN EVERY PROCESS, against
19.7 s and 489 MB to parse the gz from scratch. An eval harness that starts one
process per case pays one of those 731 times: 35 minutes of pure unpickling,
or four hours of parsing, and half a gigabyte of resident memory that the OS
can never reclaim, because it is anonymous heap and no second process can
share it.

This file is 39.7 MB on disk, takes 7.0 s to build ONCE, and maps in 0.05 ms
and 0.3 MB.

The corpus index solved exactly this problem, so ConceptNet gets the same
shape: sorted strings you binary-search in place, and flat u32/f32 arrays you
index into. Nothing is decoded until it is asked for, the pages are clean and
file-backed, and a second process shares them.

    MAGIC     8   b"AEVECN01"
    u32       n_terms
    TERMS         count + (count+1) u32 offsets + utf8 blob   -- SORTED
    ADJ_OFF       (n+1) x u32   into the entry array
    ADJ           n_edges x (u32 term_id, f32 weight)
"""
from __future__ import annotations

import mmap
import os
import struct

MAGIC = b"AEVECN01"


def build(net: dict, out: str) -> str:
    """`{term: {other: weight}}` -> the flat file. Done once, offline."""
    terms = sorted(net)
    ids = {t: i for i, t in enumerate(terms)}
    blob = "".join(terms).encode("utf-8")
    offs, at = [0], 0
    for t in terms:
        at += len(t.encode("utf-8"))
        offs.append(at)

    adj_off, ents = [0], []
    for t in terms:
        #: SORTED BY WEIGHT, so `bridge(word, k)` is a slice and not a sort.
        for o, w in sorted(net[t].items(), key=lambda kv: -kv[1]):
            j = ids.get(o)
            if j is not None:
                ents.append((j, w))
        adj_off.append(len(ents))

    tmp = out + ".tmp"
    with open(tmp, "wb") as f:
        f.write(MAGIC)
        f.write(struct.pack("<I", len(terms)))
        f.write(struct.pack("<I", len(terms)))
        f.write(struct.pack(f"<{len(offs)}I", *offs))
        f.write(blob)
        while f.tell() % 8:
            f.write(b"\0")
        f.write(struct.pack(f"<{len(adj_off)}I", *adj_off))
        for j, w in ents:
            f.write(struct.pack("<If", j, w))
    os.replace(tmp, out)
    return out


class Net:
    """The same `{term: {other: weight}}` interface, read in place."""

    def __init__(self, path):
        self._f = open(path, "rb")
        self.mm = mmap.mmap(self._f.fileno(), 0, access=mmap.ACCESS_READ)
        if self.mm[:8] != MAGIC:
            raise ValueError("not an AEVECN01 file: %s" % path)
        self.n = struct.unpack_from("<I", self.mm, 8)[0]
        self._off = 16
        self._blob = self._off + 4 * (self.n + 1)
        end = self._blob + struct.unpack_from("<I", self.mm, self._off + 4 * self.n)[0]
        end += (-end) % 8
        self._aoff = end
        self._ents = end + 4 * (self.n + 1)

    def _term(self, i):
        a = struct.unpack_from("<I", self.mm, self._off + 4 * i)[0]
        b = struct.unpack_from("<I", self.mm, self._off + 4 * i + 4)[0]
        return bytes(self.mm[self._blob + a:self._blob + b])

    def _find(self, k):
        kb = k.encode("utf-8") if isinstance(k, str) else k
        lo, hi = 0, self.n
        while lo < hi:
            m = (lo + hi) // 2
            if self._term(m) < kb:
                lo = m + 1
            else:
                hi = m
        return lo if lo < self.n and self._term(lo) == kb else -1

    def __contains__(self, k):
        return self._find(k) >= 0

    def __len__(self):
        return self.n

    def get(self, k, default=None):
        i = self._find(k)
        if i < 0:
            return {} if default is None else default
        a = struct.unpack_from("<I", self.mm, self._aoff + 4 * i)[0]
        b = struct.unpack_from("<I", self.mm, self._aoff + 4 * i + 4)[0]
        out = {}
        for j in range(a, b):
            t, w = struct.unpack_from("<If", self.mm, self._ents + 8 * j)
            out[self._term(t).decode("utf-8", "replace")] = w
        return out

    def __getitem__(self, k):
        return self.get(k)

    def top(self, k, n=12):
        """The n strongest neighbours -- a SLICE, because ADJ is weight-sorted."""
        i = self._find(k)
        if i < 0:
            return []
        a = struct.unpack_from("<I", self.mm, self._aoff + 4 * i)[0]
        b = min(a + n, struct.unpack_from("<I", self.mm, self._aoff + 4 * i + 4)[0])
        out = []
        for j in range(a, b):
            t, w = struct.unpack_from("<If", self.mm, self._ents + 8 * j)
            out.append((self._term(t).decode("utf-8", "replace"), w))
        return out

    def close(self):
        self.mm.close()
        self._f.close()
