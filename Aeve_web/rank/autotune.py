"""autotune -- push Hit@10 as high as it will go, and say what is stopping it.

THE GOAL, AND THE THING THAT DECIDES WHETHER IT IS REACHABLE

The target is 100% Hit@10, ideally 100% Hit@5. Weights cannot get you there on
their own, and it is worth being exact about why: a case whose target function
retrieval never returned is not in the candidate pool at all, so NO weight
vector ranks it anywhere. The reachable maximum is

    CEILING = (cases whose target survived retrieval) / (all cases)

Every run prints it first. If the ceiling is 92%, then 92% IS 100% for a
tuner, and the remaining 8% is a retrieval problem -- a wider scope, more
candidates, a better expansion -- not a weights problem. Chasing it here would
only mean overfitting the cases that are already reachable.

So this reports three numbers that are usually conflated:

    CEILING        what retrieval made possible
    ACHIEVED       what the tuned weights actually get
    GAP            reachable cases still ranked outside the cut  <- tunable

and, for the gap, it names the offending cases so they can be looked at rather
than guessed about.

HOW IT SEARCHES

Scoring is a matrix multiply (`align` removed every string comparison from the
inner loop), so a full evaluation over 350 cases is well under a millisecond
and a search of tens of thousands of evaluations is affordable. Three stages
per restart:

  1. COORDINATE DESCENT on a coarse grid -- gets into the right basin fast.
  2. COMPASS SEARCH with a shrinking step -- continuous refinement that a grid
     cannot express.
  3. RANDOM PERTURBATION accepting only improvements -- shakes out the ties
     that the first two sit on, because Hit@k is a step function and both
     deterministic searches stall on plateaus.

OBJECTIVE: LEXICOGRAPHIC, NOT A WEIGHTED BLEND

    (Hit@cut, ...every tighter cut..., MRR)      e.g. --cut 20 gives
    (Hit@20, Hit@10, Hit@5, Hit@1, MRR)

compared as a tuple. `--cut` sets the FIRST rung, and nothing wider than it is
optimised at all -- under a top-10 product cutoff, trading a top-10 case for
two top-20 ones is a loss, and the objective has to say so. Hit@cut is never
traded away for a better MRR, which a
blended objective would happily do. MRR is last and exists only to break the
ties the step metrics leave everywhere -- without it the search has nothing to
climb and stops on the first plateau.

MODEL SELECTION IS CROSS-VALIDATED, NOT EYEBALLED

`--group auto` runs k-fold CV inside TRAIN over the three parameterisations
(9 / 27 / 135 parameters), picks the one with the best mean validation Hit@10,
refits it on all of TRAIN, and scores TEST once. That is the honest way to
answer "how many weights should each layer get" -- the alternative is running
all three against TEST and picking the winner, which is fitting to TEST with
extra steps.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import align as A                                             # noqa: E402
import evaluate as E                                          # noqa: E402
import tune as T                                              # noqa: E402

GRID = T.GRID


# --------------------------------------------------------------------------- #
LADDER = (20, 10, 5, 1)


def cuts_for(cut: int):
    """The lexicographic ladder for a chosen `cut`, widest FIRST.

    `--cut 20` means "get it into the top 20 above all else, and only then
    tighten". So the tuple starts at 20 and descends. `--cut 10` never
    optimises Hit@20 at all -- a weight vector that trades a top-10 case for
    two top-20 ones is a LOSS under a top-10 product cutoff, and the objective
    has to say so. A cut not on the ladder is used as its own first rung.
    """
    below = [k for k in LADDER if k < cut]
    return (cut,) + tuple(below) if cut not in LADDER else \
        tuple(k for k in LADDER if k <= cut)


def objective(cache: E.Cache, w, cases, cut: int = 10):
    """(Hit@cut, ...tighter cuts..., MRR) as fractions. Compared as a tuple.

    Lexicographic: a configuration wins on Hit@cut or it does not win, and the
    tighter cuts only break ties. That is what a product cutoff MEANS -- if
    the answer has to be in the top `cut` to be worth sending to an LLM, then
    one more case inside the cut beats any amount of reordering inside it.
    """
    r = cache.ranks(cache.scores(w), cases)
    n = max(1, len(r))
    return tuple(float((r <= k).sum()) / n for k in cuts_for(cut)) + (
        float(np.where(np.isfinite(r), 1.0 / np.maximum(r, 1), 0.0).sum() / n),)


def ceiling(cache: E.Cache, cases):
    """The best Hit@k any weight vector could reach on these cases."""
    return float((cache.target_of[cases] >= 0).sum()) / max(1, len(cases))


class Search:
    def __init__(self, cache, M, cases, rng, verbose=True, cut=10):
        self.cache, self.M, self.cases = cache, M, cases
        self.rng, self.verbose, self.cut = rng, verbose, cut
        self.evals = 0

    def f(self, theta):
        self.evals += 1
        return objective(self.cache, self.M @ theta, self.cases, self.cut)

    # -- stage 1 ---------------------------------------------------------- #
    def descend(self, theta, best, rounds=5):
        for _ in range(rounds):
            moved = False
            for j in range(len(theta)):
                cur = theta[j]
                for v in GRID:
                    if v == theta[j]:
                        continue
                    theta[j] = v
                    s = self.f(theta)
                    if s > best:
                        best, cur, moved = s, v, True
                theta[j] = cur
            if not moved:
                break
        return theta, best

    # -- stage 2 ---------------------------------------------------------- #
    def compass(self, theta, best, step=4.0, shrink=0.5, min_step=0.05):
        """Move one coordinate by +/- step; shrink when no direction helps.

        The grid cannot express 1.37, and on a step-function objective the
        difference between 1.0 and 1.37 is sometimes a whole case.
        """
        while step >= min_step:
            moved = False
            for j in range(len(theta)):
                for d in (step, -step):
                    old = theta[j]
                    theta[j] = old + d
                    s = self.f(theta)
                    if s > best:
                        best, moved = s, True
                    else:
                        theta[j] = old
            if not moved:
                step *= shrink
        return theta, best

    # -- stage 3 ---------------------------------------------------------- #
    def perturb(self, theta, best, tries=400, scale=2.0):
        """Hit@k is flat almost everywhere; the deterministic stages stop on a
        plateau that a joint move can still step off. Only improvements are
        kept, so this can never make the result worse."""
        for i in range(tries):
            k = 1 + int(self.rng.integers(0, max(1, len(theta) // 3)))
            trial = theta.copy()
            idx = self.rng.choice(len(theta), size=k, replace=False)
            trial[idx] += self.rng.normal(0, scale * (1 - i / tries), size=k)
            s = self.f(trial)
            if s > best:
                theta, best = trial, s
        return theta, best

    def run(self, theta):
        best = self.f(theta)
        theta, best = self.descend(theta, best)
        theta, best = self.compass(theta, best)
        theta, best = self.perturb(theta, best)
        return theta, best


def fit(cache, M, cases, restarts=8, seed=0, verbose=True,
        patience=0, max_restarts=200, cut=10):
    """ONE weight vector for ALL of `cases`. Restart until it stops moving.

    THE WEIGHTS ARE GLOBAL, AND THAT IS THE WHOLE DESIGN. `objective` scores
    the entire case set at once and `theta` is a single vector; there is no
    per-case fitting anywhere in this file. A per-case weight would be a
    weight fitted to the answer -- it would report ~100% and mean nothing,
    because at run time you have one dial setting and a bug you have not seen.

    `patience` makes the restart count a FLOOR rather than a budget: keep
    restarting from new random points, and stop only when `patience`
    consecutive restarts fail to beat the best score. A restart is a fresh
    random start, so "ten in a row found nothing better" is a real statement
    about the search having converged -- unlike a fixed count, which stops
    wherever the budget ran out and tells you nothing.

    `max_restarts` is the hard stop, so a flat objective cannot spin forever.
    """
    rng = np.random.default_rng(seed)
    best_theta = None
    best_score = (-1.0,) * (len(cuts_for(cut)) + 1)
    stuck = 0
    r = 0
    limit = max(restarts, max_restarts) if patience else restarts
    while r < limit:
        theta = (np.zeros(M.shape[1], dtype=np.float64) if r == 0
                 else rng.choice(GRID, size=M.shape[1]).astype(np.float64))
        s = Search(cache, M, cases, rng, verbose, cut=cut)
        theta, score = s.run(theta)
        better = score > best_score
        if better:
            best_theta, best_score = theta, score
            stuck = 0
        else:
            stuck += 1
        if verbose:
            print(f"      restart {r + 1}: "
                  f"Hit@10 {100 * score[0]:5.1f}%  Hit@5 {100 * score[1]:5.1f}%  "
                  f"Hit@1 {100 * score[2]:5.1f}%  MRR {score[3]:.3f}  "
                  f"({s.evals:,} evals)"
                  + ("   <- new best" if better
                     else f"   no gain ({stuck}/{patience})" if patience
                     else ""), flush=True)
        r += 1
        if patience and r >= restarts and stuck >= patience:
            if verbose:
                print(f"      CONVERGED: {patience} restarts in a row found "
                      f"nothing better than "
                      f"Hit@10 {100 * best_score[0]:.1f}% / "
                      f"Hit@5 {100 * best_score[1]:.1f}% / "
                      f"Hit@1 {100 * best_score[2]:.1f}%  "
                      f"(stopped at restart {r})", flush=True)
            break
    else:
        if verbose and patience:
            print(f"      STOPPED AT THE CAP ({limit} restarts) without "
                  f"{patience} quiet ones in a row -- the search was still "
                  f"moving. Raise --max-restarts if you want it finished.",
                  flush=True)
    return best_theta, best_score


# --------------------------------------------------------------------------- #
def cross_validate(cache, group, cases, folds, restarts, seed, cut=10):
    """Mean validation Hit@cut for one parameterisation. TEST is never touched."""
    M, names = T.build_basis(group)
    rng = np.random.default_rng(seed)
    order = rng.permutation(cases)
    parts = np.array_split(order, folds)
    scores = []
    for k in range(folds):
        val = parts[k]
        tr = np.concatenate([parts[i] for i in range(folds) if i != k])
        theta, _s = fit(cache, M, tr, restarts=restarts, seed=seed + k,
                        verbose=False, cut=cut)
        v = objective(cache, M @ theta, val, cut)
        scores.append(v[0])
        print(f"      fold {k + 1}/{folds}: train {len(tr)} / val {len(val)}"
              f"   val Hit@{cut} {100 * v[0]:5.1f}%", flush=True)
    return float(np.mean(scores)), M, names


def pareto(cache: E.Cache, w, cases, gate=None):
    """Cases no REWEIGHTING of the three layers can rescue.

    Antigravity's observation, made mechanical. If some other candidate beats
    the target on structure AND lexical AND name simultaneously, then for any
    non-negative combination of those three aggregates that candidate still
    scores higher -- the target is Pareto-dominated and the tuner is wasting its
    time on that case.

    Scope, stated precisely so the number is not over-read: this is exact for
    reweighting the THREE LAYER AGGREGATES at the current structural weights.
    Changing the weights WITHIN the structural block changes the structure
    aggregate itself and can undo the domination, so a case counted here is
    unwinnable by turning the layer dials, not unwinnable in principle.
    """
    st, lx, nm = cache.parts(w, gate)
    out = []
    for ci in cases:
        t = cache.target_of[ci]
        if t < 0:
            continue                                   # a retrieval miss, not this
        lo, hi = cache.case_starts[ci], cache.case_ends[ci]
        s_, l_, n_ = st[lo:hi], lx[lo:hi], nm[lo:hi]
        k = t - lo
        ge = (s_ >= s_[k]) & (l_ >= l_[k]) & (n_ >= n_[k])
        gt = (s_ > s_[k]) | (l_ > l_[k]) | (n_ > n_[k])
        dom = int(np.sum(ge & gt))
        if dom:
            out.append((int(ci), dom))
    return out


def failures(cache, w, cases, cut=10, limit=25):
    r = cache.ranks(cache.scores(w), cases)
    rows = []
    for i, ci in enumerate(cases):
        if r[i] <= cut:
            continue
        t = cache.target_of[ci]
        rows.append({
            "case": int(ci),
            "rank": None if not np.isfinite(r[i]) else int(r[i]),
            "reason": ("target never retrieved -- RETRIEVAL, not ranking"
                       if t < 0 else "ranked too low -- tunable"),
            "target": str(cache.cand_key[t]) if t >= 0 else "",
            "pool": int(cache.case_pool[ci]),
        })
    rows.sort(key=lambda d: (d["rank"] is None, d["rank"] or 0), reverse=True)
    return rows[:limit], len(rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cache")
    ap.add_argument("--group", default="auto",
                    choices=("auto", "coarse", "mid", "full"),
                    help="auto = choose by cross-validation inside TRAIN")
    ap.add_argument("--folds", type=int, default=5)
    ap.add_argument("--restarts", type=int, default=8,
                    help="MINIMUM restarts of the final fit. With --patience "
                         "it is a floor, not a budget.")
    ap.add_argument("--patience", type=int, default=10,
                    help="stop the final fit when this many restarts in a row "
                         "fail to improve the best score. 0 = do exactly "
                         "--restarts and stop.")
    ap.add_argument("--max-restarts", type=int, default=200,
                    help="hard stop, so a flat objective cannot spin forever")
    ap.add_argument("--cv-restarts", type=int, default=3)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--zero", default="",
                    help="comma-separated basis names held at ZERO for the "
                         "whole search -- the ablation switch. `--zero "
                         "sense_sim` asks what the run would have been "
                         "without that layer, on the SAME cache, so the "
                         "comparison is not confounded by a rebuild.")
    ap.add_argument("--cut", type=int, default=10, help="the k in Hit@k to chase")
    ap.add_argument("--out", default="weights_auto.json")
    ap.add_argument("--report", default="", help="write per-case failures here")
    ap.add_argument("--gate", default="auto", choices=("auto", "none", "conf"),
                    help="none = structure and names weighted side by side. "
                         "conf = the Dynamic Confidence formula, "
                         "conf*name + (1-conf)*structure. auto picks by CV. "
                         "It is a MODE, not a weight: a tunable blend would be "
                         "bilinear and would cost the fast scoring path.")
    ap.add_argument("--fit-all", action="store_true",
                    help="fit on TRAIN+TEST. The result is a best fit, NOT a "
                         "generalisation estimate, and is labelled as such.")
    a = ap.parse_args()

    cache = E.Cache(a.cache)
    train = (np.arange(cache.n_cases) if a.fit_all else cache.train)
    allc = np.arange(cache.n_cases)



    print(f"\n{'=' * 72}")
    print(f"  AUTOTUNE   {a.cache}")
    print(f"{'=' * 72}")
    print(f"  {cache.n_cases} cases, {cache.n_cands:,} candidates, "
          f"{len(cache.pair_row):,} pairs")
    print(f"  split: {len(cache.train)} train / {len(cache.test)} test"
          + ("   [--fit-all: fitting on BOTH]" if a.fit_all else ""))
    if cache.oracle:
        print("  ORACLE INJECTION WAS ON WHEN THIS CACHE WAS BUILT -- the "
              "ceiling below is 100%\n  by construction and means nothing.")

    # THE CEILING, BEFORE ANY TUNING. This is the number that decides whether
    # 100% is even on the table.
    print(f"\n  --- CEILING (what retrieval made possible) ---")
    for label, sel in (("ALL  ", allc), ("TRAIN", cache.train),
                       ("TEST ", cache.test)):
        if len(sel):
            c = ceiling(cache, sel)
            print(f"    {label}  {100 * c:5.1f}%   "
                  f"({int((cache.target_of[sel] >= 0).sum())}/{len(sel)} cases "
                  f"have their target in the pool at all)")
    top = ceiling(cache, allc)
    if top < 1.0:
        miss = int((cache.target_of[allc] < 0).sum())
        print(f"\n    {miss} case(s) can NEVER be ranked -- their target is not "
              f"in the candidate pool.")
        print(f"    No weight vector reaches 100% Hit@{a.cut} on this cache. "
              f"{100 * top:.1f}% is the maximum,")
        print(f"    and the remaining {100 * (1 - top):.1f}% is retrieval: "
              f"widen the scope, raise --max-cands,")
        print(f"    or improve the expansion, then rebuild features.")

    #: K-FOLD ON TWO CASES IS NOT A MEASUREMENT, IT IS ARITHMETIC ON AN EMPTY
    #: SET. `np.array_split(2 cases, 5)` yields three EMPTY validation folds,
    #: `objective` divides by `max(1, 0)` and returns 0.0, and the run then
    #: prints "val Hit@10 0.0%" five times and picks a parameterisation by
    #: comparing zeros. That is what a smoke run on three cases produced, and
    #: it reads like a catastrophic result instead of a meaningless one.
    #:
    #: So the folds are clamped to what the data can carry, and below four
    #: training cases there is no selection at all -- the smallest basis and
    #: no gate, stated plainly.
    folds = max(2, min(a.folds, len(train) // 2)) if len(train) >= 4 else 0
    if folds != a.folds:
        print(f"\n  NOTE: --folds {a.folds} with {len(train)} training case(s) "
              f"would leave empty validation folds."
              + (f" Using {folds}." if folds
                 else " Cross-validation is SKIPPED entirely."))
    a.folds = folds
    if not folds:
        # Nothing to select WITH, so nothing is selected: smallest basis, no
        # gate, and the reason printed where the result appears.
        print(f"\n  --- SELECTION SKIPPED ---")
        print(f"    {len(train)} training case(s) cannot choose a gate or a "
              f"basis by cross-validation.\n    Using the coarse basis and "
              f"gate=none. Every number below is a SMOKE TEST of\n    the "
              f"machinery, not a measurement of anything.")
        if a.gate == "auto":
            a.gate = "none"
        if a.group == "auto":
            a.group = "coarse"

    # -- GATE SELECTION, by the same CV that picks the basis --------------- #
    t0 = time.perf_counter()
    if a.gate == "auto":
        print(f"\n  --- GATE ({a.folds}-fold CV inside TRAIN) ---")
        best_gate, best_g = None, -1.0
        for g in ("none", "conf"):
            cache.gate = g
            M0, _n0 = T.build_basis("coarse")
            m, _M, _N = cross_validate(cache, "coarse", train, a.folds,
                                       a.cv_restarts, a.seed, cut=a.cut)
            print(f"    gate={g:5s}  mean val Hit@{a.cut} {100 * m:5.1f}%")
            if m > best_g:
                best_gate, best_g = g, m
        cache.gate = best_gate
        print(f"    chosen: gate={best_gate}"
              + ("   (the Dynamic Confidence formula wins here)"
                 if best_gate == "conf" else
                 "   (weighting the layers side by side wins here)"))
    else:
        cache.gate = a.gate
        print(f"\n  gate: {cache.gate}")

    if a.group == "auto":
        print(f"\n  --- MODEL SELECTION ({a.folds}-fold CV inside TRAIN) ---")
        results = {}
        for g in ("coarse", "mid", "full"):
            M, names = T.build_basis(g)
            print(f"    {g} ({M.shape[1]} parameters):")
            mean, M, names = cross_validate(cache, g, train, a.folds,
                                            a.cv_restarts, a.seed, cut=a.cut)
            results[g] = (mean, M, names)
            print(f"      mean val Hit@{a.cut} {100 * mean:5.1f}%")
        # Ties go to the FEWEST parameters. Cross-validation cannot separate
        # models that score identically, and when it cannot, the smaller one
        # is the one that will hold up on data neither of them has seen.
        group = min(results, key=lambda g: (-results[g][0],
                                            results[g][1].shape[1]))
        _m, M, names = results[group]
        print(f"\n    chosen: {group} ({M.shape[1]} parameters) -- best mean "
              f"validation Hit@{a.cut}")
        print(f"    (a group that wins on TRAIN and loses here is overfitting; "
              f"that is what CV is for)")
    else:
        group = a.group
        M, names = T.build_basis(group)
        print(f"\n  basis: {group}, {M.shape[1]} parameters")

    print(f"\n  --- FINAL FIT on {len(train)} case(s) ---")
    zeroed = set()
    if a.zero:
        want = {x.strip() for x in a.zero.split(",") if x.strip()}
        cols = [i for i, n in enumerate(names) if n in want]
        missing = want - {names[i] for i in cols}
        if missing:
            raise SystemExit(f"  --zero: no such basis name(s) {sorted(missing)}"
                             f"\n  available: {names}")
        M = M.copy()
        M[:, cols] = 0.0
        zeroed = want
        print(f"  ABLATION: {sorted(want)} held at zero for this run")
    theta, score = fit(cache, M, train, restarts=a.restarts, seed=a.seed,
                       patience=a.patience, max_restarts=a.max_restarts,
                       cut=a.cut)
    w = M @ theta
    dt = time.perf_counter() - t0

    print(f"\n  search finished in {dt:.1f}s")
    print("  weights per layer:")
    for nme, v in sorted(zip(names, theta), key=lambda kv: -abs(kv[1])):
        if nme in zeroed:
            # theta can drift on a column M has zeroed -- it changes nothing.
            # Printing the drifted value reads as "the ablated layer still got
            # weight", which is the opposite of what happened.
            print(f"    {nme:26s} {0.0:+.3f}   (HELD AT ZERO)")
        elif abs(v) > 1e-9:
            print(f"    {nme:26s} {v:+.3f}")

    title = ("TUNED -- FITTED ON EVERY CASE (not a generalisation estimate)"
             if a.fit_all else
             f"TUNED ({group}) -- TEST WAS NOT SEEN DURING THE SEARCH")
    print(E.report(cache, w, title))

    # -- THE PRODUCT LINE ------------------------------------------------- #
    # Everything else here is diagnosis. THIS is the ship/no-ship number:
    # under top 10 the LLM gets a small enough pool to be worth the token
    # saving; past top 20 the target never reaches it and the whole funnel
    # was spent for nothing.
    sel = cache.test if len(cache.test) else cache.train
    lab = "TEST" if len(cache.test) else "TRAIN (no test split)"
    m = cache.metrics(w, sel)
    c = 100 * ceiling(cache, sel)
    n = max(1, m["n"])
    print(f"\n  --- PRODUCT CUTOFF, {lab} ({m['n']} cases) ---")
    for k, want in ((10, "the target"), (20, "worst case still usable")):
        pct = 100 * m[f"hit{k}"] / n
        verdict = ("MEETS IT" if pct >= 99.9 else
                   f"{c - pct:.1f} points of it are RANKING"
                   if pct < c else "at the retrieval ceiling")
        print(f"    Hit@{k:<2d} {m[f'hit{k}']:4d}/{m['n']:<4d} {pct:5.1f}%   "
              f"({want})   ceiling {c:5.1f}%  ->  {verdict}")
    print(f"    Anything ranked past 20 is a miss for the product whatever "
          f"its MRR says.")

    # GAP ANALYSIS: what is left, and whose problem it is.
    print(f"\n  --- WHAT IS STILL MISSING AT Hit@{a.cut} ---")
    for label, sel in (("TRAIN", cache.train), ("TEST ", cache.test)):
        if not len(sel):
            continue
        rows, total = failures(cache, w, sel, a.cut)
        unreach = sum(1 for r in rows if r["rank"] is None)
        tunable = total - sum(1 for r in rows if r["rank"] is None)
        print(f"    {label}  {total} case(s) outside the top {a.cut}: "
              f"{unreach} unreachable (retrieval), "
              f"{total - unreach} ranked too low (tunable)")
        for r in rows[:8]:
            print(f"        case {r['case']:4d}  "
                  f"rank {str(r['rank'] or 'never'):>6s}  pool {r['pool']:4d}  "
                  f"{r['target'][:52]}")

    # -- PARETO: which remaining cases the dials cannot reach -------------- #
    print(f"\n  --- PARETO (cases no LAYER REWEIGHTING can rescue) ---")
    for label, sel in (("TRAIN", cache.train), ("TEST ", cache.test)):
        if not len(sel):
            continue
        dom = pareto(cache, w, sel)
        have = int((cache.target_of[sel] >= 0).sum())
        print(f"    {label}  {len(dom)}/{have} target(s) are beaten on "
              f"structure AND lexical AND name at once")
        for ci, n in dom[:6]:
            print(f"        case {ci:4d}  dominated by {n} candidate(s)")
    print("    A dominated case cannot be fixed by moving the layer dials -- "
          "it needs a better\n    guess, a better retrieval, or a new feature. "
          "Tuning past this point is noise.")

    payload = {"group": group, "cut": a.cut, "gate": cache.gate,
               "theta": [float(x) for x in theta], "names": names,
               "w": [float(x) for x in w],
               "ceiling_all": ceiling(cache, allc),
               "fit_all": bool(a.fit_all),
               "train": cache.metrics(w, cache.train),
               "test": cache.metrics(w, cache.test) if len(cache.test) else None,
               "feature_names": list(A.FEATURE_NAMES) + list(A.SCALAR_NAMES)}
    json.dump(payload, open(a.out, "w"), indent=1)
    print(f"\n  wrote {a.out}")
    if a.report:
        rows, _n = failures(cache, w, allc, a.cut, limit=10 ** 6)
        json.dump(rows, open(a.report, "w"), indent=1)
        print(f"  wrote {a.report}  ({len(rows)} case(s) outside the top "
              f"{a.cut}, with the reason for each)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
