"""tune -- a real autotuner: it searches, it searches on TRAIN ONLY, it says so.

WHAT WENT WRONG BEFORE

`tune_massive.py` printed `=== OPTIMAL UNIVERSAL POINTS FOUND (TRAIN SET) ===`
above a hardcoded dictionary. `best_op` was a literal, `op_w` was assigned and
never read, and there was no search in the file at all -- so the train/test
split, the one honest thing in it, was proving nothing: identical fixed weights
were being evaluated on both halves.

The tuners that DID search -- `tune_weights_6d` (4,096 grid points) and
`tune_all_weights` (~390 coordinate steps) -- had no holdout whatsoever and
reported their own best training score as the result. On 20 cases, Hit@10 takes
21 distinct values; searching thousands of configurations and reporting the
maximum measures the search, not the ranker.

Both halves of that are fixed here: the search runs, it only ever sees TRAIN,
and TEST is scored exactly once at the end.

OVERFITTING IS FOUGHT WITH PARAMETER COUNT, NOT WITH HOPE

The full feature vocabulary is 135 weights. Fitting 135 parameters to ~300
cases by maximising a step-function metric will memorise the training set. So
the search runs over a TIED parameterisation: a small vector theta is expanded
to the full weight vector by a fixed matrix.

    coarse   9 parameters   one weight per outcome, plus the three scalars
    mid     27 parameters   outcome x {control, data, exit, other}
    full   135 parameters   every outcome-kind pair, for comparison only

`coarse` is the default. `--group full` is offered so the gap between it and
`coarse` on TEST can be looked at directly -- if `full` wins on TRAIN and loses
on TEST, that is overfitting made visible rather than argued about.

The objective is MRR, not Hit@10. MRR moves for every small improvement in
position; Hit@k is a step function, so most weight changes leave it exactly
flat and coordinate descent has nothing to descend. Hit@k is still reported.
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
from symbolic import KINDS                                    # noqa: E402

CONTROL = ("BRANCH_TRUE", "BRANCH_FALSE", "LOOP_BODY", "LOOP_EMPTY", "TRY",
           "EXCEPT", "FINALLY", "WITH", "MATCH_CASE")
DATA = ("ASSIGN", "AUGASSIGN", "EXPR", "CALL")
EXIT = ("RETURN", "RAISE", "YIELD")
FAMILIES = (("control", CONTROL), ("data", DATA), ("exit", EXIT))


def family_of(kind):
    for name, ks in FAMILIES:
        if kind in ks:
            return name
    return "other"


def build_basis(group: str):
    """-> (M, names). w = M @ theta, so the search is over theta."""
    n_full = A.N_FEATURES + A.N_SCALARS
    if group == "full":
        names = list(A.FEATURE_NAMES) + list(A.SCALAR_NAMES)
        return np.eye(n_full, dtype=np.float32), names

    if group == "coarse":
        names = list(A.OUTCOMES) + list(A.SCALAR_NAMES)
    elif group == "mid":
        names = [f"{o}:{f}" for o in A.OUTCOMES
                 for f, _ in list(FAMILIES) + [("other", ())]]
        names += list(A.SCALAR_NAMES)
    else:
        raise SystemExit(f"unknown --group {group!r}")

    idx = {n: i for i, n in enumerate(names)}
    M = np.zeros((n_full, len(names)), dtype=np.float32)
    for fi, fname in enumerate(A.FEATURE_NAMES):
        outcome, kind = fname.split(":", 1)
        key = outcome if group == "coarse" else f"{outcome}:{family_of(kind)}"
        M[fi, idx[key]] = 1.0
    for si, sname in enumerate(A.SCALAR_NAMES):
        M[A.N_FEATURES + si, idx[sname]] = 1.0
    return M, names


#: The values a coordinate is tried at. Negative entries matter: an
#: unpredicted branch SHOULD be able to cost a candidate points, and the old
#: op-weight grids were non-negative only, so "this evidence is bad news" was
#: not expressible.
GRID = (-8.0, -4.0, -2.0, -1.0, -0.5, 0.0, 0.5, 1.0, 2.0, 4.0, 8.0, 16.0)


def objective(cache: E.Cache, w, cases):
    """MRR at FUNCTION level. One number, and the one being optimised."""
    return cache.metrics(w, cases, by_file=False)["mrr"]


def coordinate_descent(cache, M, theta, cases, rounds=4, verbose=True):
    best = theta.copy()
    best_score = objective(cache, M @ best, cases)
    for r in range(rounds):
        moved = False
        for j in range(len(best)):
            cur = best[j]
            for v in GRID:
                if v == cur:
                    continue
                trial = best.copy()
                trial[j] = v
                s = objective(cache, M @ trial, cases)
                if s > best_score + 1e-12:
                    best_score, best, moved = s, trial, True
            if verbose and best[j] != cur:
                print(f"      round {r + 1}  θ[{j}] {cur:g} -> {best[j]:g}"
                      f"   train MRR {best_score:.4f}", flush=True)
        if not moved:
            if verbose:
                print(f"      round {r + 1}: no coordinate improved; stopping")
            break
    return best, best_score


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cache")
    ap.add_argument("--group", default="coarse",
                    choices=("coarse", "mid", "full"))
    ap.add_argument("--restarts", type=int, default=6)
    ap.add_argument("--rounds", type=int, default=4)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", default="weights.json")
    ap.add_argument("--eval-only", default="",
                    help="score an existing weights.json and stop")
    a = ap.parse_args()

    cache = E.Cache(a.cache)
    M, names = build_basis(a.group)
    print(f"  cache: {cache.n_cases} cases, {cache.n_cands:,} candidates, "
          f"{cache.n_groups:,} groups, {len(cache.pair_row):,} pairs")
    print(f"  split: {len(cache.train)} train / {len(cache.test)} test")
    print(f"  basis: {a.group}, {M.shape[1]} free parameters")

    if a.eval_only:
        w = np.array(json.load(open(a.eval_only))["w"], dtype=np.float32)
        print(E.report(cache, w, f"weights from {a.eval_only}"))
        return 0

    if not len(cache.train):
        raise SystemExit("  no TRAIN cases -- nothing to search on")

    # BASELINES, SCORED FIRST. A tuned number means nothing without the number
    # it has to beat, and "lexical alone" is what the pipeline already had.
    zero = np.zeros(A.N_FEATURES + A.N_SCALARS, dtype=np.float32)
    lex_only = zero.copy()
    lex_only[A.N_FEATURES + A.SCALAR_INDEX["lexical"]] = 1.0
    lex_name = lex_only.copy()
    lex_name[A.N_FEATURES + A.SCALAR_INDEX["name_sim"]] = 1.0
    print(E.report(cache, lex_only, "BASELINE 1 -- lexical retrieval score only"))
    print(E.report(cache, lex_name, "BASELINE 2 -- lexical + guessed-name similarity"))

    rng = np.random.default_rng(a.seed)
    t0 = time.perf_counter()
    best_theta, best_train = None, -1.0
    for r in range(a.restarts):
        theta = (np.zeros(M.shape[1], dtype=np.float32) if r == 0
                 else rng.choice(GRID, size=M.shape[1]).astype(np.float32))
        print(f"\n  restart {r + 1}/{a.restarts} "
              f"(start {'zeros' if r == 0 else 'random'})", flush=True)
        theta, score = coordinate_descent(cache, M, theta, cache.train,
                                          rounds=a.rounds)
        print(f"    -> train MRR {score:.4f}")
        if score > best_train:
            best_theta, best_train = theta, score
    dt = time.perf_counter() - t0

    w = M @ best_theta
    print(f"\n  search: {a.restarts} restarts in {dt:.1f}s "
          f"(best TRAIN MRR {best_train:.4f})")
    print("  theta:")
    for n, v in zip(names, best_theta):
        if v:
            print(f"    {n:24s} {v:+g}")

    print(E.report(cache, w,
                   f"TUNED ({a.group}, {M.shape[1]} params) -- "
                   f"TEST WAS NOT SEEN DURING THE SEARCH"))

    tr = cache.metrics(w, cache.train)["mrr"]
    te = cache.metrics(w, cache.test)["mrr"] if len(cache.test) else float("nan")
    print(f"\n  GENERALISATION GAP   train MRR {tr:.4f}  test MRR {te:.4f}"
          f"   ({100 * (tr - te) / max(tr, 1e-9):+.0f}% drop)")
    print("  A large gap means the search fitted the training cases. Compare "
          "--group coarse\n  against --group full: if full wins on train and "
          "loses on test, that is the answer.")

    json.dump({"group": a.group, "theta": [float(x) for x in best_theta],
               "names": names, "w": [float(x) for x in w],
               "train_mrr": float(tr), "test_mrr": float(te),
               "feature_names": list(A.FEATURE_NAMES) + list(A.SCALAR_NAMES)},
              open(a.out, "w"), indent=1)
    print(f"\n  wrote {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
