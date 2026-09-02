"""sense_vec -- give every token real coordinates, so "near" can exist.

    python sense_vec.py --root D:/L2D --cases l2d/cases.json
                        --symptoms l2d/symptoms.json --terms l2d/terms.json
                        --sweep 3,8,32,128 --wordnet 0,0.5

WHY THE OTHER SPACE COULD NOT WORK

`sense.py` gives every token a NAMED axis. In a space like that there is no
such thing as "close": `s:repeat.v.01` and `s:iteration.n.01` are exactly as
far apart as `s:repeat.v.01` and `s:polonium.n.01`. Two axes either match or
they do not, so the only way anything ever scores is a literally shared symbol
-- and every failure measured on L2D is the same failure, no shared symbol:
`hang`/`loop`, `streak`/`roll`, `crash`/`exception`.

Stems, synsets and synthesised source were all attempts to MANUFACTURE a shared
symbol. None of them changed the geometry, because there was no geometry.

WHAT THIS DOES INSTEAD

Every token gets `k` real numbers -- a position. Two tokens can then be near
each other WITHOUT SHARING ANYTHING, which is the property the problem needs
and the sparse space structurally cannot have.

    1. co-occurrence      which tokens appear near which, from the repo itself
    2. PPMI               so that "appears with everything" counts for nothing
    3. WordNet incidence  optional: each word x the synsets it belongs to, so
                          A @ A.T is "these two words share senses". This is
                          what gives a REPORT word a position when the repo has
                          never said it -- without it, a word the repo does not
                          use has no coordinates at all.
    4. SVD                factorise. Each token falls out with k numbers.
    5. centroid           a line is the weighted mean of its tokens' points; a
                          function is its lines; a query is its words.

THE POINT OF THE FACTORISATION, AND IT IS THE WHOLE ARGUMENT

SVD propagates similarity TRANSITIVELY. If `hang` co-occurs with `timeout`,
and `timeout` with `loop`, and `loop` with `while`, then `hang` and `while`
land near each other in the factorised space even though they never once
appear together. That transitive closure is what "close meaning" actually is,
mechanically, and it is exactly what a sparse space throws away.

Whether it beats symbol matching on real bug reports is an open question that
this file exists to answer, not to assert. `--sweep` fits several dimension
counts and prints them next to the sparse baseline on the same cases.

THE TIME TERM is a multiplier in the score, `2 ** (-age_days / half_life)`, not
a coordinate -- a date has no direction and giving it one corrupts the
distances of everything else.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
import warnings
from collections import Counter, defaultdict

import numpy as np

warnings.filterwarnings("ignore", category=SyntaxWarning)

HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.dirname(os.path.dirname(HERE)), os.path.dirname(HERE), HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

MIN_PIECE = 3


# --------------------------------------------------------------------------- #
def corpus_pieces(web):
    """Every identifier piece the repo uses, with counts."""
    import c2e_web as W
    t = Counter()
    for tok in web.vocab:
        if tok[:1].isalpha():
            for p in W.split_ident(tok):
                if len(p) >= MIN_PIECE:
                    t[p.lower()] += 1
    return t


def cooccurrence(web, index, window=0):
    """Symmetric co-occurrence counts over the token stream.

    `window=0` means "same line", which is the honest unit here: a line is a
    statement, and two identifiers in one statement are related by the
    program's own structure rather than by a sliding window chosen to make the
    numbers look good. Larger windows are available to sweep.
    """
    import c2e_web as W
    C = defaultdict(float)
    for _fi, _li, seq in web.lines:
        ids = []
        for t in seq:
            if t[:1].isalpha():
                for p in W.split_ident(t):
                    p = p.lower()
                    if len(p) >= MIN_PIECE and p in index:
                        ids.append(index[p])
        if len(ids) < 2:
            continue
        if window <= 0:
            for a in range(len(ids)):
                for b in range(a + 1, len(ids)):
                    i, j = ids[a], ids[b]
                    if i != j:
                        C[(i, j)] += 1.0
                        C[(j, i)] += 1.0
        else:
            for a in range(len(ids)):
                for b in range(a + 1, min(len(ids), a + 1 + window)):
                    i, j = ids[a], ids[b]
                    if i != j:
                        w = 1.0 / (b - a)
                        C[(i, j)] += w
                        C[(j, i)] += w
    return C


def ppmi(C, n):
    """Positive pointwise mutual information, as a sparse COO triple.

    Raw counts make the commonest token nearest to everything, which is the
    keyword floor in another costume. PPMI divides out how often each token
    appears on its own, so `self` -- in every line and therefore informative
    about nothing -- ends up near zero with everything.
    """
    from scipy.sparse import coo_matrix
    if not C:
        return coo_matrix((n, n), dtype=np.float32)
    rows = np.fromiter((k[0] for k in C), dtype=np.int32, count=len(C))
    cols = np.fromiter((k[1] for k in C), dtype=np.int32, count=len(C))
    vals = np.fromiter(C.values(), dtype=np.float64, count=len(C))
    tot = vals.sum()
    marg = np.zeros(n, dtype=np.float64)
    np.add.at(marg, rows, vals)
    with np.errstate(divide="ignore", invalid="ignore"):
        p = np.log((vals / tot) / ((marg[rows] / tot) * (marg[cols] / tot)))
    p[~np.isfinite(p)] = 0.0
    p = np.maximum(p, 0.0)
    keep = p > 0
    return coo_matrix((p[keep].astype(np.float32),
                       (rows[keep], cols[keep])), shape=(n, n))


def synset_incidence(words, index):
    """word x synset, so A @ A.T is "how many senses do these two share".

    THIS IS WHAT GIVES A REPORT WORD A POSITION AT ALL. `hang` may never appear
    in the repo, so co-occurrence knows nothing about it; but it shares synsets
    with words the repo does use, and through them it gets coordinates. Without
    this the dense space can only place tokens the corpus already speaks, which
    is the same dead end as before.
    """
    from scipy.sparse import coo_matrix
    try:
        from nltk.corpus import wordnet as wn
        wn.synsets("test")
    except Exception:                                          # noqa: BLE001
        print("  vec: no WordNet -- co-occurrence only, and report words the "
              "repo never uses will have NO position")
        return coo_matrix((len(index), 1), dtype=np.float32)
    sid, rows, cols, vals = {}, [], [], []
    for w in words:
        i = index.get(w)
        if i is None:
            continue
        try:
            syns = wn.synsets(w)[:8]
        except Exception:                                      # noqa: BLE001
            continue
        for sy in syns:
            for name in [sy.name()] + [h.name() for h in sy.hypernyms()[:2]]:
                j = sid.setdefault(name, len(sid))
                rows.append(i)
                cols.append(j)
                #: A DIRECT SENSE OUTWEIGHS AN INHERITED ONE. Without the
                #: decay a hypernym every word shares would dominate.
                vals.append(1.0 if name == sy.name() else 0.4)
    if not sid:
        return coo_matrix((len(index), 1), dtype=np.float32)
    A = coo_matrix((np.array(vals, dtype=np.float32),
                    (np.array(rows), np.array(cols))),
                   shape=(len(index), len(sid)))
    return A


def embed(web, extra_words, k, wordnet=0.5, window=0, verbose=True):
    """-> (vocab list, index, V) where V[i] is token i's k coordinates."""
    from scipy.sparse import csr_matrix
    from scipy.sparse.linalg import svds
    counts = corpus_pieces(web)
    vocab = sorted(set(counts) | {w for w in extra_words
                                  if len(w) >= MIN_PIECE})
    index = {w: i for i, w in enumerate(vocab)}
    n = len(vocab)
    M = ppmi(cooccurrence(web, index, window), n).tocsr()
    if wordnet > 0:
        A = synset_incidence(vocab, index).tocsr()
        if A.shape[1] > 1:
            S = (A @ A.T).astype(np.float32)
            #: SCALE THE TWO SOURCES TO COMPARABLE SIZE FIRST. They are counts
            #: in different units; blending them raw would let whichever
            #: happens to be bigger decide everything.
            mm = M.max() or 1.0
            ss = S.max() or 1.0
            M = (M / mm) + wordnet * (S / ss)
            M = csr_matrix(M)
    kk = max(2, min(k, min(M.shape) - 2))
    U, s, _Vt = svds(M.astype(np.float64), k=kk)
    order = np.argsort(-s)
    U, s = U[:, order], s[order]
    #: HALF THE SINGULAR VALUES, the standard LSA choice: raw U throws away how
    #: much each direction explains, U@diag(s) lets the first direction (which
    #: is usually just "how common is this token") swamp the rest.
    V = U * (s ** 0.5)
    nrm = np.linalg.norm(V, axis=1, keepdims=True)
    V = V / np.where(nrm > 0, nrm, 1.0)
    if verbose:
        print(f"  vec: {n:,} tokens -> {kk} dimensions   "
              f"(wordnet blend {wordnet}, window {window or 'line'})")
    return vocab, index, V.astype(np.float32)


# --------------------------------------------------------------------------- #
def point_of(pieces, index, V, idf=None):
    """A weighted centroid. A bag of tokens becomes ONE position."""
    num = np.zeros(V.shape[1], dtype=np.float64)
    tot = 0.0
    for p, w in pieces.items():
        i = index.get(p)
        if i is None:
            continue
        ww = w * (idf.get(p, 1.0) if idf else 1.0)
        if ww <= 0:
            continue
        num += ww * V[i]
        tot += ww
    if tot <= 0:
        return None
    v = num / tot
    nn = np.linalg.norm(v)
    return (v / nn) if nn > 0 else None


def web_score(Mx, V, anchors, gamma=1.0, floor=0.0):
    """THE SHELL. Score against many anchor points instead of one centroid.

    A centroid is a bad summary of a multi-modal query. A report that says
    "settings", "click" and "penalty" has three unrelated regions, and their
    mean sits in the empty space BETWEEN them -- near nothing, which is exactly
    the failure `wrong -> settings, handle, click, lib, hpp` looks like.

    So keep every landed identifier and every sense as its OWN point, and let
    them form a shell around the region the bug lives in.

    THE LINKS ARE THE USEFUL PART. Anchors that sit near each other corroborate:
    if `consecutive`, `sixes` and `roll` are all mutually close, that region is
    real. An anchor far from every other one is almost always a bad swap --
    `streak` landing on `uvicorn`, `host`, `sandbox` -- and it hangs off the
    shell instead of sitting in it. So each anchor's weight is multiplied by its
    average agreement with the rest:

        conf_i = sum_j!=i  w_j * cos(a_i, a_j)  /  sum_j!=i  w_j
        w_i'   = w_i * max(conf_i, 0) ** gamma

    which is a SELF-CLEANING term: the space itself demotes the swap that went
    somewhere no other evidence points, with nothing hand-written about which
    senses are wrong.
    """
    if not anchors:
        return None, []
    idx = np.array([i for i, _w in anchors], dtype=np.int64)
    w = np.array([wt for _i, wt in anchors], dtype=np.float64)
    A = V[idx]                                   # m x k
    L = A @ A.T                                  # m x m, all unit rows
    np.fill_diagonal(L, 0.0)
    denom = w.sum() - w
    conf = (L * w[None, :]).sum(axis=1) / np.where(denom > 0, denom, 1.0)
    conf = np.maximum(conf, floor)
    w2 = w * (conf ** gamma)
    if w2.sum() <= 0:
        w2 = w
    sims = Mx @ A.T                              # n_funcs x m
    return (sims @ w2) / w2.sum(), list(zip(idx.tolist(), w2.tolist(),
                                            conf.tolist()))


def pieces_of(landed, terms, words, index, min_w=0.5, cap=0):
    """-> [(vocab index, weight)] anchors, from the swap FIRST.

    The landing weights are already what they need to be: 1.0 when rule one
    fired, 0.9 when the repo speaks the word, 0.7 x similarity when it came
    through WordNet. They were built as confidences, so they are used as
    mixing coefficients rather than being recomputed.
    """
    import c2e_web as W
    acc = {}

    def put(tok, w):
        for piece in W.split_ident(str(tok)):
            p = piece.lower()
            i = index.get(p)
            if i is not None and len(p) >= MIN_PIECE:
                acc[i] = max(acc.get(i, 0.0), w)

    for tok, w in (landed or {}).items():
        if float(w) >= min_w:
            put(tok, float(w))
    for t in terms or ():
        put(t, 0.75)
    for t in words or ():
        put(t, 0.5)
    out = sorted(acc.items(), key=lambda kv: -kv[1])
    return out[:cap] if cap else out


def neighbours(word, vocab, index, V, n=10):
    i = index.get(word)
    if i is None:
        return []
    sims = V @ V[i]
    top = np.argsort(-sims)[:n + 1]
    return [(vocab[j], float(sims[j])) for j in top if j != i][:n]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", required=True)
    ap.add_argument("--cases", required=True)
    ap.add_argument("--symptoms", required=True)
    ap.add_argument("--terms", default="")
    ap.add_argument("--sweep", default="3,8,32,128")
    ap.add_argument("--wordnet", default="0,0.5")
    ap.add_argument("--window", type=int, default=0)
    ap.add_argument("--query", default="english,landed,web",
                    help="how the query becomes a position(s)")
    ap.add_argument("--gamma", type=float, default=1.0)
    ap.add_argument("--anchors", type=int, default=0,
                    help="cap the swap at its N most confident identifiers")
    ap.add_argument("--near", default="hang,loop,streak,token,board,error",
                    help="print nearest neighbours for these, as a sanity read")
    ap.add_argument("--out", default="")
    a = ap.parse_args()

    import c2e_web as W
    try:
        import thinking.web_locator as WL
    except Exception:                                          # noqa: BLE001
        import web_locator as WL                               # type: ignore

    cases = json.load(open(a.cases, encoding="utf-8"))
    cases = cases.get("cases", cases) if isinstance(cases, dict) else cases
    syms = [s.get("symptom", "") if isinstance(s, dict) else str(s)
            for s in json.load(open(a.symptoms, encoding="utf-8"))]
    terms = json.load(open(a.terms, encoding="utf-8")) if a.terms else {}
    web = WL._web(a.root)

    # ---- the corpus, as token bags per function (no senses, no stems) ----- #
    rel_of = [os.path.relpath(p, a.root).replace(os.sep, "/") for p in web.files]
    fbag = defaultdict(Counter)
    for fi, li, seq in web.lines:
        fn = web.func_of(fi).get(li, "")
        if not fn:
            continue
        key = f"{rel_of[fi]}::{fn}"
        for t in seq:
            if t[:1].isalpha():
                for p in W.split_ident(t):
                    if len(p) >= MIN_PIECE:
                        fbag[key][p.lower()] += 1
    keys = sorted(fbag)
    df = Counter()
    for b in fbag.values():
        df.update(b.keys())
    idf = {p: math.log(len(keys) / k) for p, k in df.items() if k}

    qwords = []
    for i, _c in enumerate(cases):
        qwords += list(W.english_words(syms[i] if i < len(syms) else ""))
        qwords += [str(x).lower() for x in terms.get(str(i), [])]
    qwords = [w.lower() for w in qwords]

    print(f"\n  {len(keys):,} functions, {len(cases)} cases\n")
    modes = [m.strip() for m in a.query.split(",") if m.strip()]
    print(f"  {'dims':>5s} {'wordnet':>8s} {'query':9s} {'median':>7s} "
          f"{'top1':>5s} {'top5':>5s} {'top10':>6s} {'top20':>6s}")
    print(f"  {'-'*5} {'-'*8} {'-'*9} {'-'*7} {'-'*5} {'-'*5} {'-'*6} {'-'*6}")
    results, shown = [], False
    for wn_w in [float(x) for x in a.wordnet.split(",") if x.strip()]:
        for k in [int(x) for x in a.sweep.split(",") if x.strip()]:
            vocab, index, V = embed(web, qwords, k, wn_w, a.window,
                                    verbose=False)
            P, ok = {}, []
            for key in keys:
                p = point_of(fbag[key], index, V, idf)
                if p is not None:
                    P[key] = p
                    ok.append(key)
            Mx = np.stack([P[key] for key in ok]) if ok else np.zeros((0, k))
            ranks = {m: [] for m in modes}
            for i, c in enumerate(cases):
                tgt = f"{(c.get('file') or '').replace(chr(92), '/')}::{c.get('qname')}"
                words = list(W.english_words(syms[i] if i < len(syms) else ""))
                tms = [str(x).lower() for x in terms.get(str(i), [])]
                try:
                    landed = web.land_english(words, only=None, hop=0.5)
                except Exception:                              # noqa: BLE001
                    landed = None

                def rank_of(sims):
                    if sims is None or tgt not in P:
                        return len(keys)
                    order = np.argsort(-sims)
                    return next((j + 1 for j, oi in enumerate(order)
                                 if ok[oi] == tgt), len(keys))

                if "english" in modes:
                    bag = Counter(words)
                    for x in tms:
                        bag[x] += 1
                    q = point_of(bag, index, V, idf)
                    ranks["english"].append(
                        rank_of(Mx @ q) if q is not None else len(keys))
                anchors = pieces_of(landed, tms, words, index, cap=a.anchors)
                if "landed" in modes:
                    #: THE SAME CENTROID FORMULA, DIFFERENT INPUTS. The point is
                    #: built from repo identifiers -- whose coordinates come from
                    #: real co-occurrence -- instead of from English words, whose
                    #: coordinates come only from WordNet and carry its wrong
                    #: senses with them.
                    bag = Counter()
                    for ii, wgt in anchors:
                        bag[vocab[ii]] = max(bag.get(vocab[ii], 0.0), wgt)
                    q = point_of(bag, index, V, idf)
                    ranks["landed"].append(
                        rank_of(Mx @ q) if q is not None else len(keys))
                if "maxsim" in modes:
                    #: THE OTHER WAY TO AVOID A CENTROID IN EMPTY SPACE: keep
                    #: the anchors separate, and score a function by the FEW it
                    #: matches best rather than by all of them at once. A
                    #: function is not required to be near every word in the
                    #: report -- it only has to be near the part of it that
                    #: names what it does.
                    aw = [(ii, wgt * idf.get(vocab[ii], 1.0))
                          for ii, wgt in anchors]
                    if aw:
                        ai = np.array([i for i, _w in aw], dtype=np.int64)
                        awt = np.array([w for _i, w in aw], dtype=np.float64)
                        S = (Mx @ V[ai].T) * awt[None, :]
                        m = min(3, S.shape[1])
                        part = np.partition(S, -m, axis=1)[:, -m:]
                        ranks["maxsim"].append(rank_of(part.mean(axis=1)))
                    else:
                        ranks["maxsim"].append(len(keys))
                if "web" in modes:
                    aw = [(ii, wgt * idf.get(vocab[ii], 1.0))
                          for ii, wgt in anchors]
                    sims, _detail = web_score(Mx, V, aw, a.gamma)
                    ranks["web"].append(rank_of(sims))
            for m in modes:
                rr = ranks.get(m) or []
                if not rr:
                    continue
                row = dict(dims=int(V.shape[1]), wordnet=wn_w, query=m,
                           median=float(statistics.median(rr)),
                           top1=sum(1 for r in rr if r <= 1),
                           top5=sum(1 for r in rr if r <= 5),
                           top10=sum(1 for r in rr if r <= 10),
                           top20=sum(1 for r in rr if r <= 20),
                           ranks=rr)
                results.append(row)
                print(f"  {row['dims']:5d} {wn_w:8.2f} {m:9s} "
                      f"{row['median']:7.0f} {row['top1']:5d} {row['top5']:5d} "
                      f"{row['top10']:6d} {row['top20']:6d}", flush=True)
            if not shown and k >= 32:
                shown = True
                print(f"\n  DOES 'NEAR' MEAN ANYTHING? (k={V.shape[1]}, "
                      f"wordnet={wn_w})")
                for w in [x.strip() for x in a.near.split(",") if x.strip()]:
                    nb = neighbours(w, vocab, index, V, 8)
                    if nb:
                        print(f"    {w:10s} {', '.join(f'{x}' for x, _s in nb)}")
                    else:
                        print(f"    {w:10s} -- not in the space at all")
                print()

    print(f"""
  READ IT AGAINST THE SPARSE BASELINE, which on these same 20 cases was
  median 38, top1 3, top5 4, top10 7, top20 9.

  The neighbours list is the more informative half. If `hang` sits next to
  `loop`, `while` and `timeout`, the geometry found meaning that no symbol
  match could -- and that is the claim being tested. If it sits next to
  whatever happens to appear on the same lines, the factorisation only
  rediscovered co-occurrence and the sparse space was doing the same work more
  cheaply and more legibly.""")
    if a.out:
        json.dump(results, open(a.out, "w", encoding="utf-8"), indent=1)
        print(f"\n  wrote {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
