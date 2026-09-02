"""ablate -- what is each layer actually worth, on ONE cache, in one table.

    python ablate.py swe/swe.npz --group coarse --restarts 6 --patience 6

Fits the weights once per configuration and reports TRAIN and TEST side by
side. Every row uses the SAME cache -- the same candidates, the same alignment,
the same everything -- with some columns of the basis held at zero. A rebuild
per row would confound the layer under test with whatever else moved.

WHY THE ROWS ARE WHAT THEY ARE

  ALL LAYERS          the number you would ship
  minus <layer>       what that layer CONTRIBUTES. If removing it costs
                      nothing, it is decoration however good the idea was.
  <layer> ONLY        what that layer knows by ITSELF. A layer can contribute
                      nothing on its own and still be worth keeping if it
                      contributes in combination -- and the reverse.

Read the TEST columns, never TRAIN. TRAIN improves whenever you add a
parameter; that is what fitting is, not evidence.

AND READ THE GAP TO THE CEILING. If retrieval only found 90% of targets, a
layer cannot be blamed for the other 10% and no configuration can reach it.

ORDERING THE LAYERS

The scoring is one linear combination -- there is no "first this layer, then
that one". What this table gives you is the evidence for whether a CASCADE
would be worth building: if one layer alone is nearly as good as all of them
together, it can be the cheap first stage and the rest can rerank its top N.
If every layer is weak alone and strong together, a cascade would throw away
exactly the interaction that is doing the work, and the flat combination is
right.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import warnings

import numpy as np

warnings.filterwarnings("ignore", category=SyntaxWarning)

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import align as A                                              # noqa: E402
import autotune as AT                                          # noqa: E402
import evaluate as E                                           # noqa: E402
import tune as T                                               # noqa: E402


def configurations(names):
    """(label, kept-column-names) for every row of the table."""
    struct = [n for n in names if n in A.OUTCOMES
              or (":" in n and n.split(":")[0] in A.OUTCOMES)]
    scal = {s: [s] for s in A.SCALAR_NAMES if s in names}
    groups = {"structure": struct}
    groups.update({s: v for s, v in scal.items()})
    every = set(names)

    rows = [("ALL LAYERS", every)]
    for g, cols in groups.items():
        if cols:
            rows.append((f"minus {g}", every - set(cols)))
    for g, cols in groups.items():
        if cols:
            rows.append((f"{g} ONLY", set(cols)))
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cache")
    ap.add_argument("--group", default="coarse")
    ap.add_argument("--gate", default="none", choices=("none", "conf"))
    ap.add_argument("--restarts", type=int, default=6)
    ap.add_argument("--patience", type=int, default=6)
    ap.add_argument("--max-restarts", type=int, default=60)
    ap.add_argument("--cut", type=int, default=10)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", default="")
    a = ap.parse_args()

    cache = E.Cache(a.cache)
    cache.gate = a.gate
    M0, names = T.build_basis(a.group)
    train, test = cache.train, cache.test

    print(f"\n{'=' * 78}\n  ABLATION   {a.cache}\n{'=' * 78}")
    print(f"  {cache.n_cases} cases, {cache.n_cands:,} candidates   "
          f"train {len(train)} / test {len(test)}   basis={a.group} "
          f"gate={a.gate}")
    c_tr = AT.ceiling(cache, train) if len(train) else 0.0
    c_te = AT.ceiling(cache, test) if len(test) else 0.0
    print(f"  CEILING   train {100 * c_tr:5.1f}%   test {100 * c_te:5.1f}%"
          f"      <- no row below can exceed this")
    if len(test) < 30:
        print(f"  WARNING: {len(test)} test cases. One case is "
              f"{100 / max(1, len(test)):.0f} points; rows differing by less "
              f"than that are indistinguishable.")

    rows, out = configurations(names), []
    print(f"\n  {'configuration':22s} {'TRAIN@10':>9s} {'@20':>6s}  |  "
          f"{'TEST Hit@20':>12s} {'Hit@10':>7s} {'Hit@5':>7s} {'Hit@1':>7s} "
          f"{'MRR':>7s}")
    print(f"  {'-' * 22} {'-' * 9} {'-' * 6}  |  {'-' * 12} "
          f"{'-' * 7} {'-' * 7} {'-' * 7} {'-' * 7}")
    base = None
    for label, keep in rows:
        M = M0.copy()
        drop = [i for i, n in enumerate(names) if n not in keep]
        M[:, drop] = 0.0
        t0 = time.perf_counter()
        theta, _s = AT.fit(cache, M, train, restarts=a.restarts, seed=a.seed,
                           verbose=False, patience=a.patience,
                           max_restarts=a.max_restarts, cut=a.cut)
        w = M @ theta
        tr = cache.metrics(w, train)
        te = cache.metrics(w, test) if len(test) else dict(
            n=0, hit1=0, hit5=0, hit10=0, hit20=0, mrr=0.0)
        nte = max(1, te["n"])
        mark = ""
        if base is None:
            base = te[f"hit{a.cut}"] if f"hit{a.cut}" in te else te["hit10"]
        elif label.startswith("minus"):
            d = (te[f"hit{a.cut}"] if f"hit{a.cut}" in te else te["hit10"]) - base
            mark = f"   {d:+d} case(s) vs ALL"
        print(f"  {label:22s} "
              f"{100 * tr['hit10'] / max(1, tr['n']):8.1f}% "
              f"{100 * tr['hit20'] / max(1, tr['n']):5.1f}%  |  "
              f"{100 * te['hit20'] / nte:11.1f}% "
              f"{100 * te['hit10'] / nte:6.1f}% {100 * te['hit5'] / nte:6.1f}% "
              f"{100 * te['hit1'] / nte:6.1f}% {te['mrr']:7.3f}{mark}"
              f"   ({time.perf_counter() - t0:.0f}s)", flush=True)
        out.append({"config": label, "train": tr, "test": te,
                    "weights": {n: float(v) for n, v in zip(names, theta)
                                if abs(v) > 1e-6}})

    print(f"""
  HOW TO READ IT
    `minus X` far below ALL LAYERS  -> X is carrying real weight.
    `minus X` equal to ALL LAYERS   -> X adds nothing the others did not
                                       already have. That is the kill signal.
    `X ONLY` strong                 -> X could be a cheap FIRST STAGE, with
                                       the others reranking its top N.
    `X ONLY` weak but `minus X` bad -> X only works in combination; a cascade
                                       would destroy exactly that.
    Everything is bounded by the CEILING above -- gap to it is retrieval, not
    ranking.""")
    if a.out:
        json.dump(out, open(a.out, "w", encoding="utf-8"), indent=1)
        print(f"\n  wrote {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
