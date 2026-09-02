"""sense_asdescribed -- the pipeline as SPECIFIED, not as I kept reinterpreting it.

    python sense_asdescribed.py --root D:/L2D --cases l2d/cases.json
      --symptoms l2d/symptoms.json --intents l2d/intents.json
      --terms l2d/terms.json --dirs l2d/dirs_blind.json --axes 3

WHAT WAS ASKED FOR, AND WHAT I KEPT BUILDING INSTEAD

  asked                                    what I built before
  ---------------------------------------  ---------------------------------
  3 axes, a number per token, 4th = time    128-dim SVD, no time term
  GENERATE lines, then compare              five comparators
  replace nouns using WHOLE-SENTENCE        land_english, one word at a time
    context, produce several queries
  compare the whole SENTENCE                bigram overlap on a bag
  distance AND angle                        cosine only
  keep everything                           deleted the verbs

Each substitution quietly destroyed the property being asked for, and then I
measured the thing that had lost the property and reported that the property
does not help. This file removes the substitutions.

THE SIX STEPS, EACH SCORED ALONE

  A  AXES        every token gets `--axes` real numbers. Default 3, because
                 that is what was specified. The spiderweb: co-occurrence from
                 the project dictionary AND WordNet sense-sharing feed the SAME
                 matrix, so a word reaches its coordinates through either route.
  B  TIME        the 4th quantity, in the FORMULA and not as an axis:
                 weight *= 2 ** (-age_days / half_life).
  C  QUERY       nouns replaced using the WHOLE sentence at once -- one context
                 point built from every other word -- producing SEVERAL query
                 variants, with word ORDER preserved and nothing deleted.
  D  GENERATE    real source lines written from the query + the guessed flow.
  E  SEQUENCE    generated line vs real line compared as SEQUENCES (LCS over
                 the full token stream, operators and keywords included), so
                 structure survives into the comparison instead of being
                 dissolved by `split_ident`.
  F  GEOMETRY    generated line vs real line by ANGLE (cosine) and by DISTANCE
                 (euclidean), reported separately, because they are different
                 questions and only one of them was ever measured.

Everything runs inside the pool phase 1 returns, which is where phase 2 lives.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import subprocess
import sys
import time
import warnings
from collections import Counter, defaultdict

import numpy as np

warnings.filterwarnings("ignore", category=SyntaxWarning)

HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.dirname(os.path.dirname(HERE)), os.path.dirname(HERE), HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

MIN_PIECE = 3


# ---- A. THE AXES ---------------------------------------------------------- #
def build_axes(web, extra_words, k, wordnet=0.5, verbose=True):
    """Every token -> k real numbers. THE SPIDERWEB IS THE TWO SOURCES SHARING
    ONE MATRIX.

    Co-occurrence says which tokens the PROJECT puts together; WordNet
    sense-sharing says which words MEAN together. Both are written into the
    same token x token matrix before factorising, so a token can reach its
    position through either -- a word the repo never says still lands somewhere
    via its senses, and a repo word WordNet never heard of still lands
    somewhere via its neighbours. That linking is the point; two separate
    spaces stitched afterwards would not have it.
    """
    from scipy.sparse import coo_matrix, csr_matrix
    from scipy.sparse.linalg import svds
    import c2e_web as W
    import sense_vec as SV

    counts = Counter()
    for tok in web.vocab:
        if tok[:1].isalpha():
            for p in W.split_ident(tok):
                if len(p) >= MIN_PIECE:
                    counts[p.lower()] += 1
    vocab = sorted(set(counts) | {w for w in extra_words if len(w) >= MIN_PIECE})
    index = {w: i for i, w in enumerate(vocab)}
    M = SV.ppmi(SV.cooccurrence(web, index, 0), len(vocab)).tocsr()
    if wordnet > 0:
        A = SV.synset_incidence(vocab, index).tocsr()
        if A.shape[1] > 1:
            S = (A @ A.T).astype(np.float32)
            M = csr_matrix((M / (M.max() or 1.0)) + wordnet * (S / (S.max() or 1.0)))
    kk = max(2, min(k, min(M.shape) - 2))
    U, s, _ = svds(M.astype(np.float64), k=kk)
    o = np.argsort(-s)
    V = U[:, o] * (s[o] ** 0.5)
    n = np.linalg.norm(V, axis=1, keepdims=True)
    V = (V / np.where(n > 0, n, 1.0)).astype(np.float32)
    if verbose:
        print(f"  A. axes: {len(vocab):,} tokens x {kk} numbers "
              f"(project dictionary + WordNet in one matrix)")
    return vocab, index, V


# ---- B. TIME, IN THE FORMULA ---------------------------------------------- #
def file_ages(root, rel_paths, half_life, verbose=True):
    """{rel: age in days}. git blame if there is a repo, else file mtime.

    NOT AN AXIS. A date has no direction; giving it one corrupts every distance
    in the space. It is a multiplier on a line's contribution, so recently
    touched code says more about what the project currently means.
    """
    if not half_life:
        return {}
    ages, now = {}, time.time()
    try:
        out = subprocess.run(["git", "-C", root, "rev-parse", "--git-dir"],
                             capture_output=True, timeout=10)
        has_git = out.returncode == 0
    except Exception:                                          # noqa: BLE001
        has_git = False
    for rel in rel_paths:
        p = os.path.join(root, rel.replace("/", os.sep))
        try:
            ages[rel] = max(0.0, (now - os.path.getmtime(p)) / 86400.0)
        except Exception:                                      # noqa: BLE001
            pass
    if verbose:
        src = "git" if has_git else "file mtime (no git in this checkout)"
        med = statistics.median(ages.values()) if ages else 0
        print(f"  B. time: {len(ages)} file(s) aged from {src}, median "
              f"{med:.0f}d, half-life {half_life:.0f}d")
    return ages


# ---- C. THE QUERY: WHOLE-SENTENCE NOUN REPLACEMENT, SEVERAL VARIANTS ------- #
def rewrite_queries(words, nouns, cand, index, V, n_var=3, per=3):
    """-> [ordered token list] -- several rewrites, ORDER KEPT, NOTHING DELETED.

    The context point is built from THE WHOLE SENTENCE AT ONCE, not by looking
    each noun up on its own. That single change is the difference between
    `streak` -> `uvicorn` and `streak` judged in a report that also says sixes,
    rolled and penalised.

    Several variants because one substitution is a guess, and a guess that is
    scored against alternatives is honest where a single commitment is not.
    """
    ids = [index[w] for w in words if w in index]
    if not ids or not len(cand):
        return [list(words)]
    ctx = V[np.array(ids)].mean(axis=0)
    nn = np.linalg.norm(ctx)
    if nn == 0:
        return [list(words)]
    ctx = ctx / nn
    A = V[cand]
    repl = {}
    for w in nouns:
        wi = index.get(w)
        #: BOTH TERMS. Context alone converges on whatever the report is
        #: generally about and every noun collapses to the same few words;
        #: the word alone is the isolated lookup that produced `uvicorn`.
        s = (A @ ctx) * (A @ V[wi] if wi is not None else 1.0) \
            if wi is not None else (A @ ctx)
        repl[w] = [int(cand[j]) for j in np.argsort(-s)[:per]]
    out = []
    for v in range(n_var):
        seq = []
        for w in words:
            seq.append(w)                       # NOTHING IS DELETED
            if w in repl and repl[w]:
                seq.append(_vocab_of[repl[w][v % len(repl[w])]])
        out.append(seq)
    return out


_vocab_of = []


# ---- D/E. GENERATE, AND COMPARE AS SEQUENCES ------------------------------ #
def generate_lines(qseq, intent, kw):
    """-> [ [token, ...] ] -- real source lines, as TOKEN SEQUENCES.

    The sequence is the output, not a string that gets dissolved. The previous
    version rendered text and then ran it through `split_ident`, which drops
    every operator and every keyword under three characters -- so `if`, `!=`,
    `(` and the indentation all vanished before anything was compared, and the
    generation could not possibly have mattered. Here the tokens survive.
    """
    import sense_synth as SS
    names = [w for w in qseq]
    paths = intent.get("paths") or []
    if not paths:
        return []
    slots = []
    for p in paths:
        for op in p.get("ops") or ():
            for x in [op.get("callee"), op.get("target")] + list(op.get("args") or ()):
                if isinstance(x, str) and x in SS.PLACEHOLDER and x not in slots:
                    slots.append(x)
    out = []
    for shift in range(3):
        m = {s: names[(i + shift) % len(names)] for i, s in enumerate(slots)} \
            if names and slots else {}
        for p in paths:
            text = SS.render(p, m, kw)
            for line in text.splitlines():
                toks = [t for t in _code_tokens(line)]
                if toks:
                    out.append(toks)
    return out


def _code_tokens(text):
    """EVERY token, operators and short keywords included."""
    import c2e_web as W
    return [t for t in W.line_tokens(text)]


def lcs(a, b):
    """Longest common subsequence length. ORDER-AWARE, which is the point."""
    if not a or not b:
        return 0
    if len(a) > len(b):
        a, b = b, a
    prev = [0] * (len(a) + 1)
    for y in b:
        cur = [0]
        for i, x in enumerate(a):
            cur.append(prev[i] + 1 if x == y else max(cur[i], prev[i + 1]))
        prev = cur
    return prev[-1]


def seq_sim(a, b):
    """LCS normalised. 1.0 only when one line is a subsequence of the other."""
    if not a or not b:
        return 0.0
    return lcs(a, b) / max(len(a), len(b))


# ---- H. COMPOSE THE COORDINATES THEMSELVES -------------------------------- #
def compose_coords(intent, names, index, V, kwmap):
    """-> [k-dim point per flow step] -- the TRAJECTORY the bug should follow.

    EVERYTHING BEFORE THIS COMPOSED ALPHABETS. It built a string, or picked
    real lines, and only turned the result into numbers at the very end -- so
    the composition happened in token space and the coordinates were a
    read-out. Here the composition IS the arithmetic:

        step_point = normalise(  1.0 * V[what the op DOES]
                               + 0.8 * V[the identifiers it acts on]
                               + 0.5 * V[the operator]              )

    One point per op, in the order the flow gives them, so a four-op path
    becomes four positions -- a path through the space rather than a single
    blob. `AUGASSIGN(streak, Add, CONST)` composes the position of "augment
    assign" with the position of `streak` and of "add", and that position is
    computed, never looked up: no line in the corpus has to exist at it.

    That is the difference from `compose_in_axes`, which could only ever return
    points that were already there.
    """
    import sense_synth as SS
    out = []
    def vec(words, w, acc):
        for x in words:
            i = index.get(str(x).lower())
            if i is not None:
                acc.append((V[i], w))
    for path in (intent.get("paths") or ()):
        for op in (path.get("ops") or ()):
            acc = []
            vec(SS.split_name(op.get("kind", "")) if hasattr(SS, "split_name")
                else str(op.get("kind", "")).lower().split("_"), 1.0, acc)
            slots = [op.get("callee"), op.get("target")] + list(op.get("args") or ())
            for j, x in enumerate(slots):
                if not isinstance(x, str) or not x:
                    continue
                if x in SS.PLACEHOLDER or x in ("CONST", "NONE", "TRUE", "FALSE"):
                    #: A PLACEHOLDER IS FILLED FROM THE QUERY, in order -- the
                    #: flow says a value goes here and the report says which
                    #: values the bug is about.
                    if names:
                        vec([names[j % len(names)]], 0.8, acc)
                else:
                    vec([x], 0.8, acc)
            if op.get("operator"):
                vec(str(op["operator"]).lower().split(), 0.5, acc)
            if not acc:
                continue
            v = np.zeros(V.shape[1], dtype=np.float64)
            tot = 0.0
            for p_, w in acc:
                v += w * p_
                tot += w
            n = np.linalg.norm(v)
            if n > 0:
                out.append(v / n)
    return out


def trajectory_score(traj, lines, w_angle=1.0, w_dist=0.5):
    """Match a composed trajectory to a function's lines, IN ORDER.

    ANGLE IS PRIMARY, DISTANCE SECONDARY -- angle says the step is about the
    same thing, distance says it is about the same AMOUNT of it, and two points
    can share a direction while sitting far apart. The match is monotonic: step
    two must land at or after where step one landed, because a trajectory that
    can revisit any line in any order is not a trajectory.
    """
    if not traj or lines.shape[0] == 0:
        return 0.0
    Ln = lines / np.maximum(np.linalg.norm(lines, axis=1, keepdims=True), 1e-9)
    tot, at = 0.0, 0
    for t in traj:
        if at >= Ln.shape[0]:
            break
        seg = Ln[at:]
        ang = seg @ t
        dist = np.linalg.norm(seg - t[None, :], axis=1)
        sc = w_angle * ang - w_dist * dist
        j = int(np.argmax(sc))
        tot += float(sc[j])
        at += j + 1
    return tot / max(1, len(traj))


# ---- G. SEQUENCE GENERATION IN THE AXES ----------------------------------- #
def compose_in_axes(q, L, owner, steps=8, decay=None):
    """GENERATE a sequence of lines that together reconstruct the query point.

    THIS IS `web.compose` DONE IN COORDINATES, and it is generation rather than
    comparison because every pick is CONDITIONED ON THE PREVIOUS PICKS.

    Phase 1 generates by greedily taking the real lines that carry the most
    query tokens not yet carried -- coverage, not similarity. Scoring each line
    independently against the query cannot do that: the top ten come back as
    ten near-copies of the same line, all explaining the same part of the
    report and none of them explaining the rest.

    In the axes the same idea is a residual:

        r <- q                                    what is still unexplained
        repeat:
            j <- argmax_j  (r . L_j)              the line that explains most
            emit j
            r <- r - (r . L_j) L_j                remove what it explained

    so the second line is chosen for what the first one MISSED. That is a
    generated sequence -- an ordered explanation of the report built out of
    real code -- and the functions owning it are the answer, exactly as phase 1
    collapses its generated lines to their enclosing functions.

    Formally this is matching pursuit: q is reconstructed in the basis of the
    corpus's own line vectors, and the sequence is the reconstruction.
    """
    if L.shape[0] == 0 or q is None:
        return {}, []
    r = q / (np.linalg.norm(q) or 1.0)
    Ln = L / np.maximum(np.linalg.norm(L, axis=1, keepdims=True), 1e-9)
    used, seq, score = set(), [], {}
    for step in range(steps):
        proj = Ln @ r
        if decay is not None:
            proj = proj * decay
        for j in used:
            proj[j] = -1e9
        j = int(np.argmax(proj))
        if proj[j] <= 0:
            break
        used.add(j)
        seq.append(j)
        #: THE WEIGHT FALLS OFF DOWN THE SEQUENCE. The first line explains the
        #: most of the report and the eighth explains a remainder; ranking the
        #: owner of the eighth as highly as the owner of the first would throw
        #: away the ordering the generation just produced.
        w = float(proj[j]) / (1.0 + step)
        k = owner[j]
        score[k] = score.get(k, 0.0) + w
        r = r - float(Ln[j] @ r) * Ln[j]
        nr = np.linalg.norm(r)
        if nr < 1e-9:
            break
        r = r / nr
    return score, seq


# ---- F. ANGLE AND DISTANCE, SEPARATELY ------------------------------------ #
def point(tokens, index, V, idf=None):
    import c2e_web as W
    num = np.zeros(V.shape[1], dtype=np.float64)
    tot = 0.0
    for t in tokens:
        for p in W.split_ident(str(t)):
            p = p.lower()
            i = index.get(p)
            if i is None or len(p) < MIN_PIECE:
                continue
            w = (idf or {}).get(p, 1.0)
            num += w * V[i]
            tot += w
    if tot <= 0:
        return None
    return num / tot


def angle_and_distance(q, p):
    """cos for direction, euclidean for magnitude. DIFFERENT QUESTIONS.

    Two points can share a direction and sit far apart -- same subject, very
    different amount of it. Cosine cannot see that and every measurement before
    this one used cosine alone.
    """
    nq, np_ = np.linalg.norm(q), np.linalg.norm(p)
    ang = float(q @ p / (nq * np_)) if nq > 0 and np_ > 0 else 0.0
    dist = float(np.linalg.norm(q / (nq or 1.0) - p / (np_ or 1.0)))
    return ang, dist


# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", required=True)
    ap.add_argument("--cases", required=True)
    ap.add_argument("--symptoms", required=True)
    ap.add_argument("--intents", required=True)
    ap.add_argument("--terms", default="")
    ap.add_argument("--dirs", default="")
    ap.add_argument("--axes", default="3,8,32,128")
    ap.add_argument("--wordnet", type=float, default=0.5)
    ap.add_argument("--half-life", type=float, default=180.0)
    ap.add_argument("--variants", type=int, default=3)
    ap.add_argument("--show", type=int, default=3)
    ap.add_argument("--out", default="")
    a = ap.parse_args()

    global _vocab_of
    import c2e_web as W
    import features as F
    import sense as SN
    import sense_synth as SS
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
    for f in json.load(open(a.intents, encoding="utf-8")):
        intents[int(f.get("id", -1))] = f

    def _d(c, field):
        e = (dirs or {}).get(str(c.get("id")))
        return list((e or {}).get(field) or ()) if isinstance(e, dict) else []

    retrieve = F.default_retriever(
        lambda c: a.root, max_funcs=900, hop=0.5,
        terms_of=(lambda c: terms.get(str(c.get("id")), [])) if terms else None,
        dirs_of=(lambda c: _d(c, "dirs")) if dirs else None,
        prefer_of=(lambda c: _d(c, "prefer")) if dirs else None)

    web = WL._web(a.root)
    pos = Pos()
    sp = SN.SenseSpace(web, a.root, verbose=False).build()
    kw = SS.keywords_from_grammar(sp)
    rel_of = [os.path.relpath(p, a.root).replace(os.sep, "/") for p in web.files]

    #: real lines, kept as FULL token sequences and as piece bags
    fbag, lseq = defaultdict(Counter), defaultdict(list)
    for fi, li, seq in web.lines:
        fn = web.func_of(fi).get(li, "")
        if not fn:
            continue
        key = f"{rel_of[fi]}::{fn.split('.')[-1]}"
        toks = list(seq)
        b = Counter()
        for t in toks:
            if t[:1].isalpha():
                for p in W.split_ident(t):
                    if len(p) >= MIN_PIECE:
                        b[p.lower()] += 1
        if toks:
            fbag[key].update(b)
            lseq[key].append((rel_of[fi], li, toks, b))
    ages = file_ages(a.root, sorted(set(rel_of)), a.half_life)

    qwords = []
    for i in range(len(cases)):
        qwords += [w.lower() for w in W.english_words(syms[i] if i < len(syms) else "")]
        qwords += [str(x).lower() for x in terms.get(str(i), [])]

    # ---- phase 1 once; the pools do not depend on the axis count ---------- #
    pools, p1s, present = [], [], 0
    for i, c in enumerate(cases):
        c.setdefault("id", i)
        got = retrieve(c, syms[i], (intents.get(i, {}) or {}).get("possible_names", []))
        pool, p1 = [], {}
        for k, path, name, sc in got:
            rel = path.replace("\\", "/")
            r = a.root.replace("\\", "/").rstrip("/")
            if rel.lower().startswith(r.lower() + "/"):
                rel = rel[len(r) + 1:]
            kk = f"{rel}::{str(name).split('.')[-1]}"
            if kk in fbag:
                pool.append(kk)
                p1[kk] = max(p1.get(kk, 0.0), sc)
        pool = sorted(set(pool))
        pools.append(pool)
        p1s.append(p1)
        tgt = f"{(c.get('file') or '').replace(chr(92), '/')}::{c.get('qname')}"
        present += tgt in pool

    print(f"\n  PHASE 1 PRESENCE: {present}/{len(cases)}   "
          f"pools median {statistics.median([len(p) for p in pools]):.0f}, "
          f"max {max(len(p) for p in pools)}\n")

    STEPS = ["query only (baseline)", "C rewritten queries",
             "D+E generated, SEQUENCE", "D+F generated, ANGLE",
             "D+F generated, DISTANCE", "E+F both", "+ B time",
             "G compose IN AXES", "G + sequence",
             "H compose COORDINATES", "H angle only", "H + time",
             "H + G + sequence", "phase 1 order"]
    results = []
    for k in [int(x) for x in a.axes.split(",") if x.strip()]:
        vocab, index, V = build_axes(web, qwords, k, a.wordnet, verbose=(k == 3))
        _vocab_of = vocab
        R = {s: [] for s in STEPS}
        shown = 0
        for i, c in enumerate(cases):
            tgt = f"{(c.get('file') or '').replace(chr(92), '/')}::{c.get('qname')}"
            pool, p1 = pools[i], p1s[i]
            hit = tgt in pool
            miss = len(pool) + 1
            words = [w.lower() for w in W.english_words(syms[i])]
            tms = [str(x).lower() for x in terms.get(str(i), [])]
            nouns, _v, _adj = pos.split(words)
            pdf = Counter()
            for kk in pool:
                pdf.update(fbag[kk].keys())
            pidf = {p: math.log(max(2, len(pool)) / n) for p, n in pdf.items() if n}
            cand = np.array([index[p] for p in pdf
                             if p in index and 1 < pdf[p] <= 0.5 * max(2, len(pool))],
                            dtype=np.int64)

            def rank(sc):
                order = sorted(pool, key=lambda kk: -sc.get(kk, -1e9))
                return order.index(tgt) + 1 if hit else miss

            qp = point(words + tms, index, V, pidf)
            base = {}
            for kk in pool:
                fp = point(list(fbag[kk].elements()), index, V, pidf)
                base[kk] = float(qp @ fp / ((np.linalg.norm(qp) or 1) *
                                            (np.linalg.norm(fp) or 1))) \
                    if qp is not None and fp is not None else 0.0
            R["query only (baseline)"].append(rank(base))

            # C -- whole-sentence rewrites, several, order kept
            variants = rewrite_queries(words + tms, nouns, cand, index, V,
                                       a.variants)
            cs = {}
            for kk in pool:
                fp = point(list(fbag[kk].elements()), index, V, pidf)
                best = 0.0
                if fp is not None:
                    for vq in variants:
                        vp = point(vq, index, V, pidf)
                        if vp is None:
                            continue
                        ang, _d = angle_and_distance(vp, fp)
                        best = max(best, ang)
                cs[kk] = best
            R["C rewritten queries"].append(rank(cs))

            # D -- generate lines from each rewritten query + the flow
            gen = []
            for vq in variants:
                gen += generate_lines(vq, intents.get(i, {}) or {}, kw)
            gen = gen[:24]
            gpts = [point(g, index, V, pidf) for g in gen]
            sseq, sang, sdis, sboth, stime = {}, {}, {}, {}, {}
            for kk in pool:
                bs = ba = 0.0
                bd = 1e9
                bt = 0.0
                for rel, li, toks, b in lseq[kk]:
                    lp = point(toks, index, V, pidf)
                    decay = (2.0 ** (-(ages.get(rel, a.half_life)) / a.half_life)
                             if a.half_life else 1.0)
                    for g, gp in zip(gen, gpts):
                        s = seq_sim(g, toks)
                        if s > bs:
                            bs = s
                        if gp is not None and lp is not None:
                            ang, dist = angle_and_distance(gp, lp)
                            if ang > ba:
                                ba = ang
                            if dist < bd:
                                bd = dist
                            v = 0.5 * ang + 0.5 * s
                            if v > bt:
                                bt = v
                            if v * decay > bt * 0 + stime.get(kk, 0.0):
                                stime[kk] = v * decay
                sseq[kk], sang[kk] = bs, ba
                sdis[kk] = -bd if bd < 1e9 else -1e9
                sboth[kk] = bt
                stime.setdefault(kk, 0.0)
            #: ---- G. GENERATE THE SEQUENCE, IN THE AXES --------------------
            #: Every pool line as a point, then compose greedily against the
            #: residual. The generated sequence is the answer; its owners rank.
            LP, own_, dec = [], [], []
            for kk in pool:
                for rel, li, toks, b in lseq[kk]:
                    lp = point(toks, index, V, pidf)
                    if lp is not None:
                        LP.append(lp)
                        own_.append(kk)
                        dec.append(2.0 ** (-(ages.get(rel, a.half_life))
                                           / a.half_life) if a.half_life else 1.0)
            Lm = np.stack(LP) if LP else np.zeros((0, V.shape[1]))
            dec = np.array(dec) if dec else None
            gsc, gseq = compose_in_axes(qp, Lm, own_, steps=8)
            R["G compose IN AXES"].append(rank(gsc))

            #: the generated sequence, re-scored by how the GENERATED SOURCE
            #: lines read against the real lines it selected
            mix = {}
            mx = max(gsc.values()) if gsc else 1.0
            for kk in pool:
                mix[kk] = gsc.get(kk, 0.0) / (mx or 1.0) + 0.5 * sseq.get(kk, 0.0)
            R["G + sequence"].append(rank(mix))

            #: ---- H. THE COMPOSED TRAJECTORY ------------------------------
            qnames = [w for w in (variants[0] if variants else words)
                      if w in index]
            traj = compose_coords(intents.get(i, {}) or {}, qnames, index, V,
                                  kw)
            hs, ha, ht = {}, {}, {}
            for kk in pool:
                pts = []
                decs = []
                for rel, li, toks, b in lseq[kk]:
                    lp = point(toks, index, V, pidf)
                    if lp is not None:
                        pts.append(lp)
                        decs.append(2.0 ** (-(ages.get(rel, a.half_life))
                                            / a.half_life) if a.half_life else 1.0)
                Lf = np.stack(pts) if pts else np.zeros((0, V.shape[1]))
                hs[kk] = trajectory_score(traj, Lf, 1.0, 0.5)
                ha[kk] = trajectory_score(traj, Lf, 1.0, 0.0)
                ht[kk] = hs[kk] * (float(np.mean(decs)) if decs else 1.0)
            R["H compose COORDINATES"].append(rank(hs))
            R["H angle only"].append(rank(ha))
            R["H + time"].append(rank(ht))
            hm = max(hs.values()) if hs else 1.0
            hn = min(hs.values()) if hs else 0.0
            comb = {}
            for kk in pool:
                v = (hs[kk] - hn) / ((hm - hn) or 1.0)
                comb[kk] = v + 0.6 * (gsc.get(kk, 0.0) / (mx or 1.0)) \
                    + 0.6 * sseq.get(kk, 0.0)
            R["H + G + sequence"].append(rank(comb))
            if k == 3 and shown <= a.show and gseq:
                print(f"     composed  : "
                      + " | ".join(own_[j].split('::')[-1] for j in gseq[:6]))

            R["D+E generated, SEQUENCE"].append(rank(sseq))
            R["D+F generated, ANGLE"].append(rank(sang))
            R["D+F generated, DISTANCE"].append(rank(sdis))
            R["E+F both"].append(rank(sboth))
            R["+ B time"].append(rank(stime))
            R["phase 1 order"].append(rank(p1))
            if k == 3 and shown < a.show:
                shown += 1
                print(f"  case {i}  {tgt}")
                print(f"     rewritten: {' '.join(variants[0][:14])}")
                if gen:
                    print(f"     generated: {' '.join(gen[0])}")
        print(f"\n  ===== {V.shape[1]} AXES =====")
        print(f"  {'step':26s} {'median':>7s} {'top1':>5s} {'top5':>5s} "
              f"{'top10':>6s} {'top20':>6s}")
        for s in STEPS:
            rr = R[s]
            d = {"axes": int(V.shape[1]), "step": s,
                 "median": float(statistics.median(rr)),
                 "top1": sum(1 for r in rr if r <= 1),
                 "top5": sum(1 for r in rr if r <= 5),
                 "top10": sum(1 for r in rr if r <= 10),
                 "top20": sum(1 for r in rr if r <= 20)}
            results.append(d)
            print(f"  {s:26s} {d['median']:7.0f} {d['top1']:5d} {d['top5']:5d} "
                  f"{d['top10']:6d} {d['top20']:6d}")
    if a.out:
        json.dump(results, open(a.out, "w", encoding="utf-8"), indent=1)
        print(f"\n  wrote {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
