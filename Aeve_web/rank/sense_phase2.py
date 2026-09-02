"""sense_phase2 -- rank inside the pool phase 1 actually returns.

    python sense_phase2.py --root D:/L2D --cases l2d/cases.json
        --symptoms l2d/symptoms.json --terms l2d/terms.json --dirs l2d/dirs.json
        --dims 128

WHAT WAS WRONG WITH EVERY MEASUREMENT BEFORE THIS ONE

`sense_probe`, `sense_vec`, `sense_full` and `sense_solve` all ranked the WHOLE
CORPUS -- 799 functions, cold. Phase 2 never sees that. It sees the pool phase 1
hands it, which on L2D is 54 to 190 functions depending on the case.

That is not a detail, it changes three things at once:

  1. THE TASK. Picking one of 54 is a different problem from picking one of 799,
     and a median rank of 38 out of 799 may be a perfectly good rank of 5 out of
     54, or it may be a total failure -- the number cannot tell you which.
  2. THE idf. Rarity was measured across the whole repo. But ranking only ever
     has to separate the POOL, and an axis every pooled candidate shares is
     worthless however rare it is repo-wide. If phase 1 gated to `ludo/`, then
     `board` is rare in the repo and useless in the pool, and repo-level idf
     inflates exactly the axes that discriminate least.
  3. THE CEILING. A target phase 1 never returned cannot be ranked at all, and
     counting those as "median 628" silently blames the ranker for a retrieval
     failure. Here they are counted as misses, which is what they are.

So this file runs phase 1 per case through `features.default_retriever` -- the
real one, with `--terms` and `--dirs` -- and everything below is computed inside
the returned pool.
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


def key_of(path, name, root):
    rel = path.replace("\\", "/")
    r = root.replace("\\", "/").rstrip("/")
    if rel.lower().startswith(r.lower() + "/"):
        rel = rel[len(r) + 1:]
    return f"{rel}::{str(name).split('.')[-1]}"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", required=True)
    ap.add_argument("--cases", required=True)
    ap.add_argument("--symptoms", required=True)
    ap.add_argument("--terms", default="")
    ap.add_argument("--dirs", default="")
    ap.add_argument("--intents", default="")
    ap.add_argument("--dims", type=int, default=128)
    ap.add_argument("--wordnet", type=float, default=0.5)
    ap.add_argument("--max-funcs", type=int, default=900)
    ap.add_argument("--out", default="")
    a = ap.parse_args()

    import c2e_web as W
    import features as F
    import sense as SN
    import sense_vec as SV
    from sense_full import Pos
    try:
        import thinking.web_locator as WL
    except Exception:                                          # noqa: BLE001
        import web_locator as WL                               # type: ignore

    cases = json.load(open(a.cases, encoding="utf-8"))
    cases = cases.get("cases", cases) if isinstance(cases, dict) else cases
    syms = [s.get("symptom", "") if isinstance(s, dict) else str(s)
            for s in json.load(open(a.symptoms, encoding="utf-8"))]
    terms = json.load(open(a.terms, encoding="utf-8")) if a.terms else {}
    dirs = json.load(open(a.dirs, encoding="utf-8")) if a.dirs else None
    intents = {}
    if a.intents:
        for f in json.load(open(a.intents, encoding="utf-8")):
            intents[int(f.get("id", -1))] = f

    # ---- PHASE 1, the real one -------------------------------------------- #
    #: dirs.json IS {id: {"dirs": [...], "prefer": [...]}}, NOT {id: [...]}.
    #: Handing the whole dict to `dirs_of` makes `list()` return its KEYS --
    #: the gate then looks for directories literally named `dirs` and `prefer`,
    #: matches nothing, and phase 1 falls back to `scope_of` over the whole
    #: corpus. That mistake cost 8 of 20 cases their target and was reported
    #: here as a retrieval failure. It was a wiring failure.
    def _d(c, field):
        e = (dirs or {}).get(str(c.get("id")))
        if isinstance(e, dict):
            return list(e.get(field) or ())
        return list(e or ()) if field == "dirs" else []

    retrieve = F.default_retriever(
        lambda c: a.root, max_funcs=a.max_funcs, hop=0.5,
        terms_of=(lambda c: terms.get(str(c.get("id")), [])) if terms else None,
        dirs_of=(lambda c: _d(c, "dirs")) if dirs else None,
        prefer_of=(lambda c: _d(c, "prefer")) if dirs else None)

    web = WL._web(a.root)
    pos = Pos()
    rel_of = [os.path.relpath(p, a.root).replace(os.sep, "/") for p in web.files]

    #: Token bags for every function and every line, once. Phase 1 chooses
    #: WHICH of these are in play per case; it does not change what they are.
    fbag, lbag = defaultdict(Counter), defaultdict(list)
    for fi, li, seq in web.lines:
        fn = web.func_of(fi).get(li, "")
        if not fn:
            continue
        key = f"{rel_of[fi]}::{fn.split('.')[-1]}"
        b = Counter()
        for t in seq:
            if t[:1].isalpha():
                for p in W.split_ident(t):
                    if len(p) >= MIN_PIECE:
                        b[p.lower()] += 1
        if b:
            fbag[key].update(b)
            lbag[key].append((li, b))

    qwords = []
    for i, _c in enumerate(cases):
        qwords += [w.lower() for w in W.english_words(syms[i] if i < len(syms) else "")]
        qwords += [str(x).lower() for x in terms.get(str(i), [])]
    vocab, index, V = SV.embed(web, qwords, a.dims, a.wordnet, 0, verbose=True)

    sp = SN.SenseSpace(web, a.root, verbose=True).build()

    print()
    rows = []
    RANKERS = ("phase 1 order", "sparse sense", "dense (repo idf)",
               "dense (pool idf)", "dense (all words)", "generated lines",
               "dense + phase 1", "everything")
    R = {k: [] for k in RANKERS}
    gsolved = []
    import sense_synth as SS
    kwg = SS.keywords_from_grammar(sp)
    present = 0
    repo_df = Counter()
    for b in fbag.values():
        repo_df.update(b.keys())
    repo_idf = {p: math.log(len(fbag) / k) for p, k in repo_df.items() if k}

    for i, c in enumerate(cases):
        c.setdefault("id", i)
        tgt = f"{(c.get('file') or '').replace(chr(92), '/')}::{c.get('qname')}"
        symptom = syms[i] if i < len(syms) else ""
        guessed = (intents.get(i, {}) or {}).get("possible_names", [])
        got = retrieve(c, symptom, guessed)
        pool, p1 = [], {}
        for k, path, name, sc in got:
            kk = key_of(path, name, a.root)
            if kk in fbag:
                pool.append(kk)
                p1[kk] = max(p1.get(kk, 0.0), sc)
        pool = sorted(set(pool))
        hit = tgt in pool
        present += hit

        #: idf COMPUTED INSIDE THE POOL. This is the correction: rarity that
        #: matters is rarity among the candidates being separated.
        pdf = Counter()
        for k in pool:
            pdf.update(fbag[k].keys())
        pool_idf = {p: math.log(max(2, len(pool)) / k) for p, k in pdf.items() if k}

        words = [w.lower() for w in W.english_words(symptom)]
        tms = [str(x).lower() for x in terms.get(str(i), [])]
        nouns, _v, _adj = pos.split(words)

        def qpoint(idfm, toks=None):
            #: THE QUERY MUST NOT BE NARROWER THAN THE CANDIDATES. Dropping the
            #: verbs was carried over from the whole-corpus experiment, where
            #: nouns-only won -- and never re-tested inside a pool. Every
            #: function's bag holds ALL of its tokens, so querying with a
            #: subset is an asymmetry nobody chose.
            b = Counter()
            for t in (nouns + tms if toks is None else toks):
                for p in W.split_ident(str(t)):
                    if len(p) >= MIN_PIECE:
                        b[p.lower()] += 1
            return SV.point_of(b, index, V, idfm) if b else None

        def rank_dense(idfm, toks=None):
            q = qpoint(idfm, toks)
            if q is None or not pool:
                return len(pool) or 1, False
            P = []
            for k in pool:
                p = SV.point_of(fbag[k], index, V, idfm)
                P.append(p if p is not None else np.zeros(V.shape[1]))
            s = np.stack(P) @ q
            order = [pool[j] for j in np.argsort(-s)]
            return (order.index(tgt) + 1 if hit else len(pool) + 1), hit

        rp, _ = rank_dense(pool_idf)
        rr, _ = rank_dense(repo_idf)
        ra, _ = rank_dense(pool_idf, words + tms)
        R["dense (pool idf)"].append(rp)
        R["dense (repo idf)"].append(rr)
        R["dense (all words)"].append(ra)

        def norm(d):
            """Pool-local min-max. The three scores are in different units and
            blending them raw lets whichever happens to be biggest decide."""
            v = np.array([d.get(k, 0.0) for k in pool], dtype=np.float64)
            lo, hi = v.min(), v.max()
            return (v - lo) / (hi - lo) if hi > lo else np.zeros_like(v)

        def rank_by(vec):
            order = [pool[j] for j in np.argsort(-vec)]
            return order.index(tgt) + 1 if hit else len(pool) + 1

        #: ---- THE GENERATOR, INSIDE THE POOL --------------------------------
        #: The report is turned into source text and mapped into the SAME
        #: coordinate space as the candidates' lines, so the comparison is
        #: code-against-code and line-against-line -- the two pieces that were
        #: built separately today and never connected.
        gen = np.zeros(len(pool))
        it = intents.get(i, {}) or {}

        #: THE POOL'S OWN LINES, as coordinates. This is the frame everything
        #: below is solved against.
        lpts, lown = [], []
        for j, k in enumerate(pool):
            for _li, lb in (lbag.get(k) or [(0, fbag[k])]):
                lp = SV.point_of(lb, index, V, pool_idf)
                if lp is not None:
                    lpts.append(lp)
                    lown.append(j)
        Lp = np.stack(lpts) if lpts else np.zeros((0, V.shape[1]))
        lown = np.array(lown, dtype=np.int64)

        #: ---- THE IDENTIFIERS ARE SOLVED FROM THE WHOLE QUERY ---------------
        #: `land_english` is called ONE WORD AT A TIME, so the generator has
        #: always been told what to write by a per-word dictionary lookup. Here
        #: the whole report is held fixed as a base point and every word the
        #: POOL actually contains is tried in the empty slot; the winners are
        #: the ones whose resulting query lands nearest to lines that exist.
        #: The generator is then writing from the meaning of the query as a
        #: whole, against the code that is actually in scope.
        bsum = np.zeros(V.shape[1])
        btot = 0.0
        for t in words + tms:
            for pc in W.split_ident(str(t)):
                pc = pc.lower()
                ii = index.get(pc)
                if ii is None or len(pc) < MIN_PIECE:
                    continue
                wq = pool_idf.get(pc, 1.0)
                bsum += wq * V[ii]
                btot += wq
        gpool = []
        cand_pool = [p_ for p_ in pdf
                     if p_ in index and 1 < pdf[p_] <= 0.5 * max(2, len(pool))]
        if btot > 0 and Lp.shape[0] and cand_pool:
            ci = np.array([index[p_] for p_ in cand_pool], dtype=np.int64)
            wgt = float(np.mean([pool_idf.get(p_, 1.0) for p_ in cand_pool]))
            Q = (bsum / btot)[None, :] + V[ci] * (wgt / btot)
            nq = np.linalg.norm(Q, axis=1, keepdims=True)
            Q = Q / np.where(nq > 0, nq, 1.0)
            S = Q @ Lp.T
            kk = min(3, S.shape[1])
            sc = np.partition(S, -kk, axis=1)[:, -kk:].mean(axis=1)
            gpool = [cand_pool[j] for j in np.argsort(-sc)[:12]]
        if not gpool:
            try:
                lg = web.land_english(words, only=None, hop=0.5)
            except Exception:                                  # noqa: BLE001
                lg = None
            gpool = SS.identifier_pool(web, lg, tms,
                                       it.get("possible_names", []), nouns, 12)
        gsolved.append(gpool[:8])
        gpts = []
        for text, _b in SS.synthesise(sp, it, gpool, kwg, 6):
            bb = Counter()
            for t in W.line_tokens(text):
                for pc in W.split_ident(t):
                    if len(pc) >= MIN_PIECE:
                        bb[pc.lower()] += 1
            gp = SV.point_of(bb, index, V, pool_idf) if bb else None
            if gp is not None:
                gpts.append(gp)
        if gpts and Lp.shape[0]:
            #: LINE TO LINE. The generated text is a point in the same space as
            #: every candidate line, and a function scores as its best line.
            G = np.stack(gpts)
            per_line = (G @ Lp.T).max(axis=0)
            np.maximum.at(gen, lown, per_line)
        R["generated lines"].append(rank_by(gen))

        qd = qpoint(pool_idf, words + tms)
        dense_v = np.zeros(len(pool))
        if qd is not None:
            dense_v = np.stack([
                (SV.point_of(fbag[k], index, V, pool_idf)
                 if SV.point_of(fbag[k], index, V, pool_idf) is not None
                 else np.zeros(V.shape[1])) for k in pool]) @ qd
        try:
            landed = web.land_english(words, only=None, hop=0.5)
        except Exception:                                      # noqa: BLE001
            landed = None
        ops = [o.get("kind") for p_ in ((intents.get(i, {}) or {}).get("paths") or ())
               for o in (p_.get("ops") or ())]
        qb = sp.query(words, landed=landed, flow_ops=ops, extra=tms)
        ss = sorted(pool, key=lambda k: -sp.similarity(qb, k))
        R["sparse sense"].append(ss.index(tgt) + 1 if hit else len(pool) + 1)
        po = sorted(pool, key=lambda k: -p1.get(k, 0.0))
        R["phase 1 order"].append(po.index(tgt) + 1 if hit else len(pool) + 1)

        #: ---- THE BLENDS ---------------------------------------------------
        #: Phase 1's own score is EVIDENCE, not just an ordering to discard.
        #: It ranked `_generate_internal` third and both rankers pushed it to
        #: 57 and 26; a ranker that cannot see retrieval's opinion is free to
        #: destroy it.
        p1v = norm(p1)
        dn = norm({k: float(dense_v[j]) for j, k in enumerate(pool)})
        gn = norm({k: float(gen[j]) for j, k in enumerate(pool)})
        sn = norm({k: float(sp.similarity(qb, k)) for k in pool})
        R["dense + phase 1"].append(rank_by(dn + p1v))
        R["everything"].append(rank_by(dn + p1v + 0.6 * sn + 0.4 * gn))

        rows.append({"id": i, "target": tgt, "pool": len(pool), "present": hit,
                     "dense_pool_idf": rp, "dense_repo_idf": rr,
                     "sparse": R["sparse sense"][-1],
                     "phase1": R["phase 1 order"][-1],
                     "generated": R["generated lines"][-1],
                     "dense_p1": R["dense + phase 1"][-1],
                     "everything": R["everything"][-1]})
        print(f"  {i:3d}  pool {len(pool):4d}  p1 {R['phase 1 order'][-1]:4d}"
              f"  sparse {R['sparse sense'][-1]:4d}  dense {rp:4d}"
              f"  gen {R['generated lines'][-1]:4d}"
              f"  d+p1 {R['dense + phase 1'][-1]:4d}"
              f"  all {R['everything'][-1]:4d}   {tgt}")

    n = len(cases)
    print(f"\n{'=' * 72}\n  PHASE 2, INSIDE THE POOL PHASE 1 RETURNED"
          f"\n{'=' * 72}")
    print(f"  retrieval presence: {present}/{n}"
          f"   <- the ceiling; a target not in the pool is a miss for everyone")
    print(f"  pool size: median {statistics.median([r['pool'] for r in rows]):.0f}"
          f", max {max(r['pool'] for r in rows)}\n")
    print("  what the generator was told to write with, solved from the WHOLE")
    print("  query against the pool's own lines:")
    for j, g in enumerate(gsolved[:6]):
        print(f"    {j:3d}  {', '.join(g)}")
    print()
    print(f"  {'ranker':22s} {'median':>7s} {'top1':>5s} {'top5':>5s} "
          f"{'top10':>6s} {'top20':>6s}")
    out = []
    for lab in RANKERS:
        rr = R[lab]
        d = {"ranker": lab, "median": float(statistics.median(rr)),
             "top1": sum(1 for r in rr if r <= 1),
             "top5": sum(1 for r in rr if r <= 5),
             "top10": sum(1 for r in rr if r <= 10),
             "top20": sum(1 for r in rr if r <= 20)}
        out.append(d)
        print(f"  {lab:22s} {d['median']:7.0f} {d['top1']:5d} {d['top5']:5d} "
              f"{d['top10']:6d} {d['top20']:6d}")
    print("""
  `phase 1 order` is the free baseline -- retrieval's own score, no ranking at
  all. Any ranker that does not beat it is costing time to achieve nothing, and
  it is the comparison every table before this one was missing.

  `dense (repo idf)` vs `dense (pool idf)` is the second correction: whether
  rarity should be measured across the repository or across the candidates
  actually being separated.""")
    if a.out:
        json.dump({"summary": out, "cases": rows},
                  open(a.out, "w", encoding="utf-8"), indent=1)
        print(f"\n  wrote {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
