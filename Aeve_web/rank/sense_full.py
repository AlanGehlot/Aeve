"""sense_full -- the whole pipeline as described, every stage measured alone.

    python sense_full.py --root D:/L2D --cases l2d/cases.json
        --symptoms l2d/symptoms.json --intents l2d/intents.json
        --terms l2d/terms.json --dims 128

THE FIVE STAGES, AND WHY EACH ONE IS SEPARATELY SCORED

    1  SPLIT      the report into nouns / verbs / the rest
    2  SWAP       only the NOUNS, through the project dictionary
    3  SENTENCE   keep word ORDER and compare sequences, not bags
    4  COORDS     map the result into the dense space
    5  LINES      map the GENERATED source into the same space and measure
                  line-to-line distance

Every previous file here measured a whole idea at once and could not say which
part carried it. This one scores each stage on the same 20 cases against the
same functions, so a stage that contributes nothing says so.

WHY NOUNS AND VERBS CANNOT SHARE A BAG

A bug report has two kinds of word and they behave in opposite ways:

  * NOUNS name domain objects -- `dice`, `settings`, `provider`, `board`. The
    repo HAS a name for these. They swap cleanly and their coordinates come
    from real co-occurrence, which is the strong half of the space.
  * SYMPTOM VERBS -- `hangs`, `crashes`, `skips`, `freezes`. The repo has NO
    name for these, because a hang is not a thing in the code, it is a
    property of how the code RUNS. Swapping them manufactures nonsense: this
    is exactly where `streak` -> `uvicorn, sandbox, host` came from.

Averaging both into one point lets the second kind dilute the first. The
prediction this file tests is that nouns should drive IDENTIFIER matching,
verbs should drive STRUCTURE matching, and the two should never be mixed.

The part-of-speech split uses WordNet's own synset distribution rather than a
tagger -- deterministic, offline, and the same dictionary everything else here
already depends on.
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


# ---- 1. SPLIT ------------------------------------------------------------- #
class Pos:
    """Part of speech from WordNet's synset counts. No tagger, no download."""

    def __init__(self):
        try:
            from nltk.corpus import wordnet as wn
            wn.synsets("test")
            self.wn = wn
        except Exception:                                      # noqa: BLE001
            self.wn = None
        self._memo = {}

    def of(self, word):
        """-> 'n' | 'v' | 'a' | '?' -- '?' meaning WordNet has never heard of it.

        '?' IS NOT A FAILURE, it is the most interesting bucket: a report word
        WordNet does not know is usually a domain term or a literal identifier
        the user copied out of the code, and those are the best evidence in the
        whole report.
        """
        hit = self._memo.get(word)
        if hit:
            return hit
        out = "?"
        if self.wn is not None and len(word) >= MIN_PIECE:
            counts = {}
            for p in ("n", "v", "a", "r"):
                try:
                    counts[p] = len(self.wn.synsets(word, pos=p))
                except Exception:                              # noqa: BLE001
                    counts[p] = 0
            if sum(counts.values()):
                #: NOUNS WIN TIES. English derives verbs from nouns constantly
                #: (`to board`, `to roll`, `to file`) and WordNet lists both;
                #: in a bug report the domain reading is nearly always the one
                #: meant, and it is also the only one that can be swapped.
                out = max(("n", "v", "a", "r"),
                          key=lambda p: (counts[p], p == "n"))
        self._memo[word] = out
        return out

    def split(self, words):
        b = {"n": [], "v": [], "a": [], "r": [], "?": []}
        for w in words:
            b[self.of(w)].append(w)
        #: THE UNKNOWN WORDS RIDE WITH THE NOUNS. They behave like nouns for
        #: every purpose here -- they name something and they are swappable.
        return b["n"] + b["?"], b["v"], b["a"] + b["r"]


# ---- 2/3. SWAP THE NOUNS, KEEP THE ORDER ---------------------------------- #
def swapped_sentence(web, words, nouns, min_w=0.5, per_word=2):
    """-> ordered token list, with each noun replaced by repo identifiers.

    ORDER IS PRESERVED, which is the point. Everything else in this project
    throws it away at the first step, so "the parser skips a token" and "the
    token skips a parser" have been identical to every scorer built so far.
    Here the swapped words stay where they were, and stage 3 compares the
    sequence.
    """
    nounset = set(nouns)
    seq = []
    for w in words:
        if w not in nounset:
            seq.append(w)
            continue
        try:
            landed = web.land_english([w], only=None, hop=0.5)
        except Exception:                                      # noqa: BLE001
            landed = None
        got = sorted(((v, t) for t, v in (landed or {}).items() if v >= min_w),
                     reverse=True)[:per_word]
        if got:
            seq.extend(t for _v, t in got)
        else:
            #: NOT SWAPPABLE IS INFORMATION. Keeping the original word means a
            #: report term the repo has no name for still contributes, instead
            #: of being silently deleted.
            seq.append(w)
    return seq


def pieces(seq):
    import c2e_web as W
    out = []
    for t in seq:
        for p in W.split_ident(str(t)):
            if len(p) >= MIN_PIECE:
                out.append(p.lower())
    return out


def bigrams(seq):
    return {(seq[i], seq[i + 1]) for i in range(len(seq) - 1)}


def seq_score(qb, lb):
    """Ordered-bigram overlap, cosine-normalised. 0 when either side is empty."""
    if not qb or not lb:
        return 0.0
    return len(qb & lb) / math.sqrt(len(qb) * len(lb))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", required=True)
    ap.add_argument("--cases", required=True)
    ap.add_argument("--symptoms", required=True)
    ap.add_argument("--intents", default="")
    ap.add_argument("--terms", default="")
    ap.add_argument("--dims", type=int, default=128)
    ap.add_argument("--wordnet", type=float, default=0.5)
    ap.add_argument("--anchors", type=int, default=30)
    ap.add_argument("--show", type=int, default=3)
    ap.add_argument("--out", default="")
    a = ap.parse_args()

    import c2e_web as W
    import sense_vec as SV
    try:
        import thinking.web_locator as WL
    except Exception:                                          # noqa: BLE001
        import web_locator as WL                               # type: ignore

    cases = json.load(open(a.cases, encoding="utf-8"))
    cases = cases.get("cases", cases) if isinstance(cases, dict) else cases
    syms = [s.get("symptom", "") if isinstance(s, dict) else str(s)
            for s in json.load(open(a.symptoms, encoding="utf-8"))]
    terms = json.load(open(a.terms, encoding="utf-8")) if a.terms else {}
    intents = {}
    if a.intents:
        for f in json.load(open(a.intents, encoding="utf-8")):
            intents[int(f.get("id", -1))] = f
    web = WL._web(a.root)
    pos = Pos()

    # ---- the corpus: per function AND per line, tokens and order ---------- #
    rel_of = [os.path.relpath(p, a.root).replace(os.sep, "/") for p in web.files]
    fbag, lseq = defaultdict(Counter), defaultdict(list)
    for fi, li, seq in web.lines:
        fn = web.func_of(fi).get(li, "")
        if not fn:
            continue
        key = f"{rel_of[fi]}::{fn}"
        ps = []
        for t in seq:
            if t[:1].isalpha():
                for p in W.split_ident(t):
                    if len(p) >= MIN_PIECE:
                        ps.append(p.lower())
        if ps:
            fbag[key].update(ps)
            lseq[key].append(ps)
    keys = sorted(fbag)
    df = Counter()
    for b in fbag.values():
        df.update(b.keys())
    idf = {p: math.log(len(keys) / k) for p, k in df.items() if k}

    qwords = []
    for i, _c in enumerate(cases):
        qwords += [w.lower() for w in W.english_words(syms[i] if i < len(syms) else "")]
        qwords += [str(x).lower() for x in terms.get(str(i), [])]
        try:
            qwords += [t.lower() for t in
                       (web.land_english(W.english_words(syms[i]), only=None,
                                         hop=0.5) or {})]
        except Exception:                                      # noqa: BLE001
            pass

    vocab, index, V = SV.embed(web, qwords, a.dims, a.wordnet, 0, verbose=True)

    # function points, and LINE points (stage 5 needs line-to-line)
    P, ok = {}, []
    for key in keys:
        p = SV.point_of(fbag[key], index, V, idf)
        if p is not None:
            P[key] = p
            ok.append(key)
    Mx = np.stack([P[k] for k in ok])
    LP, LB, Lown = [], [], []
    for key in ok:
        for ps in lseq[key]:
            p = SV.point_of(Counter(ps), index, V, idf)
            if p is not None:
                LP.append(p)
                LB.append(bigrams(ps))
                Lown.append(key)
    LPm = np.stack(LP) if LP else np.zeros((0, V.shape[1]))
    print(f"  {len(ok):,} functions, {len(LP):,} lines with a position\n")

    MODES = ["1 all words", "2 nouns only", "3 nouns swapped",
             "4 nouns + structure", "5 sentence order", "6 generated lines",
             "7 all combined"]
    R = {m: [] for m in MODES}

    def rank_fn(sims):
        order = np.argsort(-sims)
        return {ok[j]: r + 1 for r, j in enumerate(order)}

    def rank_of(sims, tgt):
        order = np.argsort(-sims)
        return next((j + 1 for j, oi in enumerate(order) if ok[oi] == tgt),
                    len(ok))

    def by_line(scores):
        """Line scores -> one score per function: its best line."""
        out = np.full(len(ok), -1e9, dtype=np.float64)
        pos_of = {k: i for i, k in enumerate(ok)}
        for s, key in zip(scores, Lown):
            i = pos_of[key]
            if s > out[i]:
                out[i] = s
        return out

    for i, c in enumerate(cases):
        tgt = f"{(c.get('file') or '').replace(chr(92), '/')}::{c.get('qname')}"
        words = [w.lower() for w in W.english_words(syms[i] if i < len(syms) else "")]
        tms = [str(x).lower() for x in terms.get(str(i), [])]
        nouns, verbs, adjs = pos.split(words)

        def pt(toks, weights=None):
            b = Counter()
            for t in toks:
                for p in W.split_ident(str(t)):
                    if len(p) >= MIN_PIECE:
                        b[p.lower()] += 1
            return SV.point_of(b, index, V, idf) if b else None

        # 1 -- every word, the baseline
        q1 = pt(words + tms)
        R["1 all words"].append(rank_of(Mx @ q1, tgt) if q1 is not None
                                else len(ok))
        # 2 -- nouns only, nothing swapped
        q2 = pt(nouns + tms)
        s2 = Mx @ q2 if q2 is not None else np.zeros(len(ok))
        R["2 nouns only"].append(rank_of(s2, tgt) if q2 is not None
                                 else len(ok))
        # 3 -- nouns swapped through the project dictionary, order kept
        seq = swapped_sentence(web, words, nouns)
        q3 = pt(seq + tms)
        s3 = Mx @ q3 if q3 is not None else np.zeros(len(ok))
        R["3 nouns swapped"].append(rank_of(s3, tgt) if q3 is not None
                                    else len(ok))
        # 4 -- the verbs go to STRUCTURE instead of to identifiers
        it = intents.get(i, {})
        ops = [o.get("kind") for p_ in (it.get("paths") or ())
               for o in (p_.get("ops") or ())]
        opw = Counter(ops)
        struct = np.zeros(len(ok))
        if opw:
            #: The verbs never touch the identifier space. They pick out
            #: functions whose CONSTRUCTS match the guessed control flow, which
            #: is the only thing "it hangs" can honestly point at.
            want = set(opw)
            for j, key in enumerate(ok):
                have = fbag[key]
                hit = 0
                for op in want:
                    for w in str(op).lower().split("_"):
                        if len(w) >= MIN_PIECE and w in have:
                            hit += 1
                struct[j] = hit / max(1, len(want))
            m = struct.max() or 1.0
            struct = struct / m
        #: BUILT ON STAGE 2, NOT STAGE 3. Adding structure to the swapped
        #: query measured the swap's damage and the structure's contribution at
        #: the same time and could not separate them. It is added to the best
        #: query so far, which is the only way the delta means anything.
        R["4 nouns + structure"].append(
            rank_of(s2 + 0.3 * struct, tgt) if q2 is not None else len(ok))
        # 5 -- ORDER. bigram overlap of the swapped sentence against each line
        qb = bigrams(pieces(seq))
        sline = np.array([seq_score(qb, lb) for lb in LB]) if LB else np.zeros(0)
        s5 = by_line(sline) if LB else np.zeros(len(ok))
        R["5 sentence order"].append(rank_of(s5, tgt))
        # 6 -- the GENERATED source, mapped into this space, line to line
        s6 = np.full(len(ok), -1e9)
        try:
            import sense_synth as SS
            import sense as SN
            sp = getattr(main, "_sp", None)
            if sp is None:
                sp = SN.SenseSpace(web, a.root, verbose=False).build()
                main._sp = sp
            kw = SS.keywords_from_grammar(sp)
            try:
                landed = web.land_english(words, only=None, hop=0.5)
            except Exception:                                  # noqa: BLE001
                landed = None
            pool = SS.identifier_pool(web, landed, tms,
                                      it.get("possible_names", []), nouns, 12)
            best = None
            for text, _bag in SS.synthesise(sp, it, pool, kw, 6):
                gp = pt(list(W.line_tokens(text)))
                if gp is None:
                    continue
                sc = LPm @ gp
                best = sc if best is None else np.maximum(best, sc)
            if best is not None:
                s6 = by_line(best)
        except Exception as ex:                                # noqa: BLE001
            if i == 0:
                print(f"  stage 6 unavailable: {type(ex).__name__}: {ex}")
        R["6 generated lines"].append(rank_of(s6, tgt))
        # 7 -- everything, each part normalised to [0,1] first
        def nz(x):
            x = np.asarray(x, dtype=np.float64)
            x = np.where(x < -1e8, 0.0, x)
            lo, hi = x.min(), x.max()
            return (x - lo) / (hi - lo) if hi > lo else np.zeros_like(x)
        s7 = nz(s2) + 0.3 * nz(struct) + 0.5 * nz(s5) + 0.5 * nz(s6)
        R["7 all combined"].append(rank_of(s7, tgt))

        if i < a.show:
            print(f"  case {i}: nouns={nouns[:6]}")
            print(f"          verbs={verbs[:6]}  other={adjs[:4]}")
            print(f"          swapped={seq[:10]}")

    print(f"\n{'=' * 74}\n  EVERY STAGE, SAME 20 CASES, SAME {len(ok)} "
          f"FUNCTIONS\n{'=' * 74}")
    print(f"  {'stage':24s} {'median':>7s} {'top1':>5s} {'top5':>5s} "
          f"{'top10':>6s} {'top20':>6s}")
    rows = []
    for m in MODES:
        rr = R[m]
        rows.append({"stage": m, "median": float(statistics.median(rr)),
                     "top1": sum(1 for r in rr if r <= 1),
                     "top5": sum(1 for r in rr if r <= 5),
                     "top10": sum(1 for r in rr if r <= 10),
                     "top20": sum(1 for r in rr if r <= 20), "ranks": rr})
        print(f"  {m:24s} {rows[-1]['median']:7.0f} {rows[-1]['top1']:5d} "
              f"{rows[-1]['top5']:5d} {rows[-1]['top10']:6d} "
              f"{rows[-1]['top20']:6d}")
    print(f"  {'-' * 24} {'-' * 7} {'-' * 5} {'-' * 5} {'-' * 6} {'-' * 6}")
    print(f"  {'sparse baseline':24s} {38:7d} {3:5d} {4:5d} {7:6d} {9:6d}")
    print("""
  STAGE 2 vs 1 answers the noun question: if dropping every verb costs
  nothing, the verbs were never contributing and the bag was diluting itself.
  STAGE 3 vs 2 is what the project dictionary is worth on top of that.
  STAGE 5 is the only order-aware scorer ever built here.
  STAGE 6 is the generated source, finally scored in the space with real
  coordinates instead of against named axes.""")
    if a.out:
        json.dump(rows, open(a.out, "w", encoding="utf-8"), indent=1)
        print(f"\n  wrote {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
