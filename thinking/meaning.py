"""MEANING IS THE COMPANY A WORD KEEPS.

The previous version encoded how a word was SPELLED. That is the wrong thing:
`pos` and `offset` mean the same and share no letters, so no character metric
can ever connect them, and `if`/`else` collide because they look alike rather
than because they are alike.

This builds meaning from the corpus instead, by RANDOM INDEXING:

  1. every token gets a fixed sparse +-1 SIGNATURE, a few nonzero slots chosen
     by hashing its spelling. Spelling appears here once, as an arbitrary badge
     number -- two similar-looking words get unrelated signatures, which is
     correct;
  2. a token's MEANING vector is the sum of its neighbours' signatures across
     the corpus.

So `pos` and `offset` converge because both sit beside `self`, `tokens`, `len`,
`+` and `[` -- while their signatures stay unrelated. That is the property the
character version could not have.

Deterministic (its own FNV hash, not Python's randomised `hash()`), one pass, no
training and no word lists, so it makes no assumption about the language.

BOUNDED BY THE CORPUS, DELIBERATELY. A word the project never uses has no
context and therefore no meaning vector. Distributional semantics can only
relate words the code actually speaks; everything else is the ontology's job.
"""
from __future__ import annotations

import math
import os
import numpy as np

DIMS = 128
NNZ = 8
WINDOW = 4


def _fnv(s):
    h = 2166136261
    for ch in s:
        h = ((h ^ ord(ch)) * 16777619) & 0xFFFFFFFF
    return h


def signature(tok, dims=DIMS, nnz=NNZ):
    """The badge number. Sparse, +-1, and stable across processes."""
    v = np.zeros(dims, dtype=np.float32)
    h = _fnv(tok)
    for i in range(nnz):
        h = (h * 16777619 + i) & 0xFFFFFFFF
        v[h % dims] += 1.0 if (h >> 20) & 1 else -1.0
    return v


class Space:
    """Meaning vectors for one corpus."""

    def __init__(self, dims=DIMS, window=WINDOW):
        self.dims = dims
        self.window = window
        self.index = {}          # token -> row
        self.M = None            # meaning matrix, L2-normalised rows

    # ---- build ---------------------------------------------------------
    def build(self, lines, min_len=1, verbose=True, idf_ctx=True, decommon=True):
        """`idf_ctx` weights a neighbour by how rare it is; `decommon` removes
        the corpus's mean direction afterwards.

        Without them everything is similar to everything: `dice ~ board` came
        out 0.736 against `pos ~ offset` 0.756, because `self`, `.` and `=` sit
        beside every token and swamp the signal. A frequent neighbour says
        almost nothing about the word it neighbours; a rare one says a lot.
        Removing the mean direction then deletes the "this is Python" component
        that every vector shares."""
        toks = {}
        for _fi, _li, seq in lines:
            for t in seq:
                if len(t) >= min_len:
                    toks[t] = toks.get(t, 0) + 1
        self.index = {t: i for i, t in enumerate(sorted(toks))}
        n = len(self.index)
        sig = np.zeros((n, self.dims), dtype=np.float32)
        total = float(sum(toks.values())) or 1.0
        cw = np.ones(n, dtype=np.float32)
        for t, i in self.index.items():
            sig[i] = signature(t, self.dims)
            if idf_ctx:
                cw[i] = math.log(1.0 + total / max(1, toks[t]))
        M = np.zeros((n, self.dims), dtype=np.float32)
        w = self.window
        for _fi, _li, seq in lines:
            ids = [self.index.get(t) for t in seq]
            L = len(ids)
            for i, a in enumerate(ids):
                if a is None:
                    continue
                lo, hi = max(0, i - w), min(L, i + w + 1)
                for j in range(lo, hi):
                    if j == i:
                        continue
                    b = ids[j]
                    if b is not None:
                        #: NEIGHBOURS' SIGNATURES, NOT THEIR MEANINGS -- one
                        #: pass, no iteration to convergence, no drift.
                        M[a] += sig[b] * cw[b]
        nrm = np.linalg.norm(M, axis=1, keepdims=True)
        nrm[nrm == 0] = 1.0
        M = M / nrm
        if decommon and n > 2:
            mu = M.mean(axis=0)
            mn = float(np.linalg.norm(mu))
            if mn:
                mu = mu / mn
                M = M - np.outer(M @ mu, mu)
                nrm = np.linalg.norm(M, axis=1, keepdims=True)
                nrm[nrm == 0] = 1.0
                M = M / nrm
        self.M = M
        if verbose:
            print(f"  meaning: {n:,} tokens, {self.dims}d, window {w}", flush=True)
        return self

    # ---- query ---------------------------------------------------------
    def vec(self, tok):
        i = self.index.get(tok)
        return self.M[i] if i is not None else None

    def bag(self, tokens, weights=None):
        """A set of tokens -> one direction. This is the 'whole' in whole-line
        and whole-query: both sides become a single vector and are compared
        once, instead of token against token."""
        acc = np.zeros(self.dims, dtype=np.float32)
        for k, t in enumerate(tokens):
            i = self.index.get(t)
            if i is None:
                continue
            acc += self.M[i] * (1.0 if weights is None else float(weights[k]))
        n = float(np.linalg.norm(acc))
        return acc / n if n else acc

    @staticmethod
    def cos(a, b):
        return float(np.dot(a, b))


def build_cached(web, root, dims=DIMS, window=WINDOW, verbose=True,
                 idf_ctx=True, decommon=True):
    import fastbuild
    def _do():
        s = Space(dims=dims, window=window).build(
            web.lines, verbose=verbose, idf_ctx=idf_ctx, decommon=decommon)
        return {"index": s.index, "M": s.M, "dims": dims, "window": window}
    d = fastbuild.cached(f"meaning{dims}w{window}i{int(idf_ctx)}d{int(decommon)}",
                         root, _do, verbose=verbose)
    s = Space(dims=d["dims"], window=d["window"])
    s.index, s.M = d["index"], d["M"]
    return s


class Walk:
    """WHAT COMES NEXT, IN MEANING SPACE.

    `gen_agree` asked "is the next token in the corpus's successor set" and
    measured useless: the true bug line agrees 0.67 of the time, because a
    planted defect is a LEGAL line and bigram succession barely notices an
    operator swap. Fluency is a property of all code and separates nothing.

    The question worth asking is where the continuation POINTS. Two forms:

      pred   what the corpus would say next. For every token, the
             probability-weighted mean of its successors' meaning vectors --
             one vector per token, computed once. A line's predicted
             continuation is the mean of those over its first `look` tokens.
             This is independent of the line's own content: two lines made of
             the same tokens in different order predict different futures.

      next   what actually follows -- the next `n` lines of the same function.
             Independent by construction, since it reads tokens the line does
             not contain.

    Either is compared to the query direction ONCE, whole against whole.
    """

    def __init__(self, space):
        self.sp = space
        self.nextvec = None

    def build(self, lines, verbose=True):
        sp = self.sp
        n = len(sp.index)
        acc = np.zeros((n, sp.dims), dtype=np.float32)
        cnt = np.zeros(n, dtype=np.float32)
        for _fi, _li, seq in lines:
            ids = [sp.index.get(t) for t in seq]
            for i in range(len(ids) - 1):
                a, b = ids[i], ids[i + 1]
                if a is None or b is None:
                    continue
                acc[a] += sp.M[b]
                cnt[a] += 1.0
        cnt[cnt == 0] = 1.0
        acc = acc / cnt[:, None]
        nrm = np.linalg.norm(acc, axis=1, keepdims=True)
        nrm[nrm == 0] = 1.0
        self.nextvec = acc / nrm
        if verbose:
            print(f"  walk: successors for {n:,} tokens", flush=True)
        return self

    def predicted(self, seq, look=10):
        """Where this line's continuation is heading, per the corpus."""
        sp = self.sp
        acc = np.zeros(sp.dims, dtype=np.float32)
        k = 0
        for t in seq[:look]:
            i = sp.index.get(t)
            if i is None:
                continue
            acc += self.nextvec[i]
            k += 1
        if not k:
            return None
        nn = float(np.linalg.norm(acc))
        return acc / nn if nn else None


def build_walk_cached(space, web, root, verbose=True):
    import fastbuild
    def _do():
        return Walk(space).build(web.lines, verbose=verbose).nextvec
    nv = fastbuild.cached(f"walk{space.dims}", root, _do, verbose=verbose)
    w = Walk(space)
    w.nextvec = nv
    return w
