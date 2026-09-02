"""align -- turn two path sets into COUNTS, so scoring becomes a dot product.

THE ONE IDEA IN THIS FILE

The alignment between the model's guessed flow and a candidate function does
not depend on the weights. `SequenceMatcher` matches operation kinds; whether
two operands unify is a property of the two strings. Both are fixed before any
weight is chosen. Only the multiplication at the end changes.

The old scorer did not separate them, so `tune_all_weights.py` re-ran
`SequenceMatcher` and two `re.sub` passes per matched operation for every one
of its ~390 candidate weight vectors, over every candidate of every case. That
is why tuning took hours, and it is the whole reason the "autotuner" ended up
as a hardcoded literal with the search deleted.

Here `align()` runs once and returns a small integer vector; `score()` is
`features @ weights`. Tuning a thousand weight vectors costs a thousand matrix
multiplies over cached integers.

WHAT THE FEATURES MEAN

Per operation kind K, six mutually exclusive outcomes:

    MATCH_STRICT[K]  aligned, and the operands are identical INCLUDING names.
                     The candidate does the same thing to the same-named
                     things -- the strongest evidence available.
    MATCH_ISO[K]     aligned, and the operands are identical after consistent
                     renaming. Same algebra, different vocabulary. This is the
                     signal that survives a user who has no idea what the
                     identifiers are called.
    MATCH_SHAPE[K]   aligned, and the operands have the same OUTERMOST form
                     -- `COMPARE:GtE` against `COMPARE:GtE`. A model guessing
                     at unseen code writes flat operands where real code
                     carries a substituted derivation, so those two are never
                     isomorphic; without this level the operator identity --
                     the exact thing separating `>=` from `>` -- collapsed into
                     MATCH_KIND and was lost.
    MATCH_KIND[K]    aligned on kind only. `a compare happens here` and nothing
                     more.
    INSERT[K]        the candidate has an operation the guess did not predict.
    DELETE[K]        the guess predicted an operation the candidate lacks.

They are exclusive by construction, so a weight vector can express "reward
isomorphic returns, ignore isomorphic assignments, punish an unpredicted
branch" -- which the previous single `base_pts` per kind could not.

AGGREGATION, AND WHY IT IS NOT COLLAPSED HERE

The score of a candidate is `sum over guess paths of (max over candidate
paths)`, and a max over weighted sums is not a weighted sum of maxes -- so the
per-pair vectors CANNOT be added up in advance without changing the answer.
`align_all` therefore returns one row per (guess path, candidate path) pair
plus the grouping needed to do the max at scoring time. `features.py` stacks
those rows across a whole dataset and `tune.py` does max-then-sum with
`np.maximum.at`, which is exact and still vectorised.
"""
from __future__ import annotations

import difflib
from typing import Dict, List, Sequence, Tuple

from symbolic import KINDS

OUTCOMES = ("MATCH_STRICT", "MATCH_ISO", "MATCH_SHAPE", "MATCH_KIND",
            "INSERT", "DELETE")

#: The feature vocabulary. Order is the weight-vector order and is FROZEN by
#: the cache files, so append only -- never reorder, never delete.
FEATURE_NAMES: Tuple[str, ...] = tuple(
    f"{o}:{k}" for o in OUTCOMES for k in KINDS)
FEATURE_INDEX: Dict[str, int] = {n: i for i, n in enumerate(FEATURE_NAMES)}
N_FEATURES = len(FEATURE_NAMES)

#: Scalar, per-candidate features that live beside the structural ones. They
#: are appended AFTER the structural block so a weight vector is one array.
#: `sense_sim` is APPENDED, never inserted -- the order is the weight-vector
#: order and it is frozen by every cache on disk. A cache written before it
#: existed is zero-padded by `evaluate.Cache`, so old runs still load and score
#: exactly as they did.
SCALAR_NAMES: Tuple[str, ...] = ("lexical", "name_sim", "n_paths_ratio",
                                 "sense_sim")
SCALAR_INDEX: Dict[str, int] = {n: i for i, n in enumerate(SCALAR_NAMES)}
N_SCALARS = len(SCALAR_NAMES)

_OUT_BASE = {o: i * len(KINDS) for i, o in enumerate(OUTCOMES)}
_KIND_OFF = {k: i for i, k in enumerate(KINDS)}


def _slot(outcome: str, kind: str) -> int:
    off = _KIND_OFF.get(kind)
    if off is None:                       # a kind not in the frozen vocabulary
        return -1
    return _OUT_BASE[outcome] + off


Path = Sequence[Tuple[str, str, str, str]]   # [(kind, strict, iso, shape)]


def align(guess: Path, cand: Path) -> List[int]:
    """One (guess path, candidate path) pair -> the feature counts.

    The backbone match is on KINDS alone, deliberately. Matching on
    (kind, iso) instead would refuse to align a compare against a compare whose
    operands differ, and those near-misses are exactly what MATCH_KIND is for
    -- turning them into an insert plus a delete would throw away the fact that
    the two functions have the same control shape.
    """
    v = [0] * N_FEATURES
    gk = [op[0] for op in guess]
    ck = [op[0] for op in cand]
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(
            None, gk, ck, autojunk=False).get_opcodes():
        if tag == "equal":
            for d in range(i2 - i1):
                g, c = guess[i1 + d], cand[j1 + d]
                if g[1] == c[1]:
                    s = _slot("MATCH_STRICT", g[0])
                elif g[2] == c[2]:
                    s = _slot("MATCH_ISO", g[0])
                elif g[3] and g[3] == c[3]:
                    s = _slot("MATCH_SHAPE", g[0])
                else:
                    s = _slot("MATCH_KIND", g[0])
                if s >= 0:
                    v[s] += 1
        elif tag == "insert":
            for d in range(j2 - j1):
                s = _slot("INSERT", cand[j1 + d][0])
                if s >= 0:
                    v[s] += 1
        elif tag == "delete":
            for d in range(i2 - i1):
                s = _slot("DELETE", guess[i1 + d][0])
                if s >= 0:
                    v[s] += 1
        elif tag == "replace":
            # A replace is a delete and an insert that happen to be adjacent.
            # Counting it as both is what keeps the six outcomes exhaustive:
            # every operation on both sides lands in exactly one bucket, which
            # is the property the selftest checks.
            for d in range(i2 - i1):
                s = _slot("DELETE", guess[i1 + d][0])
                if s >= 0:
                    v[s] += 1
            for d in range(j2 - j1):
                s = _slot("INSERT", cand[j1 + d][0])
                if s >= 0:
                    v[s] += 1
    return v


def align_all(guess_paths: List[Path], cand_paths: List[Path],
              max_guess: int = 8, max_cand: int = 16):
    """-> (rows, guess_ids)

    `rows[i]` is the feature vector for (guess_ids[i], some candidate path).
    Callers take the max within each guess id, then sum over guess ids.

    The caps are cost control and they are the honest place for it: pairs are
    the quadratic term, and a function with 64 paths against a guess with 64
    would be 4,096 SequenceMatcher runs for one candidate. Paths are kept in
    generation order, which is source order, so the caps keep the function's
    earlier branches -- the ones a reader would consider first.
    """
    rows: List[List[int]] = []
    gids: List[int] = []
    if not guess_paths or not cand_paths:
        return rows, gids
    for gi, g in enumerate(guess_paths[:max_guess]):
        for c in cand_paths[:max_cand]:
            rows.append(align(g, c))
            gids.append(gi)
    return rows, gids


def score_reference(guess_paths, cand_paths, weights,
                    max_guess: int = 8, max_cand: int = 16) -> float:
    """The slow, obvious implementation. Exists ONLY so the selftest can prove
    the vectorised tuner agrees with it; nothing in the pipeline calls it."""
    rows, gids = align_all(guess_paths, cand_paths, max_guess, max_cand)
    if not rows:
        return 0.0
    best: Dict[int, float] = {}
    for row, gi in zip(rows, gids):
        s = sum(c * w for c, w in zip(row, weights) if c)
        if gi not in best or s > best[gi]:
            best[gi] = s
    return float(sum(max(0.0, b) for b in best.values()))
