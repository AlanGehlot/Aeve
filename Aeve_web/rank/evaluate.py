"""evaluate -- the cached features, a weight vector, and an honest number.

RANKING RULES, STATED BECAUSE THEY DECIDE THE HEADLINE

  TIES LOSE.  A candidate's rank is `1 + (how many others score higher) +
  (how many others score the same)`. Optimistic tie-breaking would report
  Hit@1 = 100% for the all-zero weight vector, since every candidate ties --
  and a tuner maximising Hit@1 would find that immediately and call it a
  discovery.

  A MISS IS A MISS.  A case whose target retrieval never returned is scored at
  rank infinity and stays in the denominator. The old evaluator dropped such
  cases during serialisation and then divided by what was left.

  FUNCTION LEVEL IS THE HEADLINE.  Every tuner in the previous generation
  except one ranked FILES -- `max` over the functions in each file -- which is
  a much easier target and is not what the shortlist stage consumes. Both are
  reported; the function-level number is the one that means "we found it".
"""
from __future__ import annotations

import numpy as np

import align as A
from features import CACHE_VERSION


class Cache:
    """The npz, plus the index structure the vectorised scorer needs."""

    def __init__(self, path):
        z = np.load(path, allow_pickle=True)
        ver = int(z["version"])
        if ver > CACHE_VERSION or ver < CACHE_VERSION - 1:
            raise SystemExit(
                f"{path}: cache version {ver}, this build expects "
                f"{CACHE_VERSION}. "
                f"Rebuild with features.py -- the feature vocabulary is "
                f"positional and a mixed cache would fit weights to columns "
                f"that no longer mean what they meant.")
        self.rows = z["rows"].astype(np.float32)
        self.pair_row = z["pair_row"]
        self.pair_group = z["pair_group"]
        self.group_cand = z["group_cand"]
        self.cand_case = z["cand_case"]
        self.cand_scalars = z["cand_scalars"].astype(np.float32)
        #: A CACHE FROM BEFORE A SCALAR EXISTED IS STILL A VALID CACHE.
        #: `SCALAR_NAMES` is append-only, so the missing columns are the
        #: newest ones and zero is exactly right for them: whatever weight the
        #: tuner puts on a column of zeros changes nothing. Refusing to load
        #: would mean rebuilding hours of retrieval to add one feature.
        if self.cand_scalars.shape[1] < A.N_SCALARS:
            miss = A.N_SCALARS - self.cand_scalars.shape[1]
            print(f"  NOTE: this cache predates "
                  f"{', '.join(A.SCALAR_NAMES[-miss:])} -- padding with zeros. "
                  f"Those layers cannot contribute to any number below.")
            self.cand_scalars = np.hstack([
                self.cand_scalars,
                np.zeros((len(self.cand_scalars), miss), np.float32)])
        self.cand_is_target = z["cand_is_target"]
        self.cand_file = z["cand_file"]
        self.cand_key = z["cand_key"]
        self.case_present_raw = z["case_present_raw"]
        self.case_present_capped = z["case_present_capped"]
        self.case_pool = z["case_pool"]
        self.case_conf = (z["case_conf"] if "case_conf" in z.files
                          else np.full(len(z["case_pool"]), 0.5, np.float32))
        #: "none" scores structure and names side by side and lets the tuner
        #: weight them. "conf" reproduces the Dynamic Confidence formula --
        #: conf * name + (1 - conf) * structure -- which is a DIFFERENT model,
        #: not a weight setting: a tunable blend between the two would be
        #: bilinear in the weights and the whole speed of this package rests on
        #: the score staying linear. So it is a mode, chosen by CV, not a knob.
        self.gate = "none"
        self.case_split = z["case_split"]
        self.oracle = bool(z["oracle"])

        self.n_cases = len(self.case_split)
        self.n_cands = len(self.cand_case)
        self.n_groups = len(self.group_cand)

        # `pair_group` is non-decreasing by construction (features.py emits
        # candidates in order and groups in first-seen order within each), so
        # the per-group max is a `reduceat` rather than an `ufunc.at` -- about
        # two orders of magnitude faster, and that difference is the whole
        # reason a real search is affordable.
        if self.n_groups:
            starts = np.searchsorted(self.pair_group,
                                     np.arange(self.n_groups), side="left")
            self.group_starts = starts.astype(np.int64)
        else:
            self.group_starts = np.zeros(0, dtype=np.int64)

        # Candidates of one case are contiguous; keep the slice bounds.
        self.case_starts = np.searchsorted(
            self.cand_case, np.arange(self.n_cases), side="left")
        self.case_ends = np.searchsorted(
            self.cand_case, np.arange(self.n_cases), side="right")

        self.train = np.flatnonzero(self.case_split == 0)
        self.test = np.flatnonzero(self.case_split == 1)

        # Which candidate is the answer, per case (-1 when retrieval missed).
        self.target_of = np.full(self.n_cases, -1, dtype=np.int64)
        tgt = np.flatnonzero(self.cand_is_target)
        self.target_of[self.cand_case[tgt]] = tgt

    # ------------------------------------------------------------------ #
    def scores(self, w, gate=None) -> np.ndarray:
        """Weight vector -> a score per candidate. All of it is linear algebra
        because `align` already did every string comparison there is."""
        gate = self.gate if gate is None else gate
        w = np.asarray(w, dtype=np.float32)
        struct_w, scalar_w = w[:A.N_FEATURES], w[A.N_FEATURES:]
        sc = self.cand_scalars
        conf = None
        if gate == "conf":
            # Per case, so it never reorders structure against itself -- it only
            # moves the balance between the name evidence and the structural
            # evidence, which is exactly what the formula is for.
            conf = self.case_conf[self.cand_case]
            sc = sc.copy()
            sc[:, A.SCALAR_INDEX["name_sim"]] *= conf
        out = sc @ scalar_w
        if self.n_groups:
            row_s = self.rows @ struct_w                  # (n_rows,)
            pair_s = row_s[self.pair_row]                 # (n_pairs,)
            best = np.maximum.reduceat(pair_s, self.group_starts)
            np.maximum(best, 0.0, out=best)               # a path contributes >= 0
            struct = np.bincount(self.group_cand, weights=best,
                                 minlength=self.n_cands).astype(np.float32)
            if conf is not None:
                struct = struct * (1.0 - conf)
            out = out + struct
        return out

    def ranks(self, scores, cases=None, by_file=False) -> np.ndarray:
        """Pessimistic rank of the target per case; np.inf when there is none."""
        cases = np.arange(self.n_cases) if cases is None else cases
        if not by_file:
            # FULLY VECTORISED, because the autotuner calls this thousands of
            # times: compare every candidate against its own case's target
            # score in one pass, then count with bincount. The per-case Python
            # loop below costs ~4ms on 350 cases, which at 20,000 evaluations
            # is 80 seconds of pure loop overhead.
            #
            # A case with no target scores NaN; every comparison against NaN is
            # False, so its counts are zero and the rank is overwritten with
            # inf afterwards.
            ts = np.where(self.target_of >= 0,
                          scores[np.maximum(self.target_of, 0)], np.nan)
            tc = ts[self.cand_case]
            gt = np.bincount(self.cand_case, weights=(scores > tc),
                             minlength=self.n_cases)
            eq = np.bincount(self.cand_case, weights=(scores == tc),
                             minlength=self.n_cases)
            r = 1.0 + gt + eq - 1.0
            r[self.target_of < 0] = np.inf
            return r[cases]

        out = np.full(len(cases), np.inf, dtype=np.float64)
        for n, ci in enumerate(cases):
            t = self.target_of[ci]
            if t < 0:
                continue                                  # retrieval missed it
            lo, hi = self.case_starts[ci], self.case_ends[ci]
            s = scores[lo:hi]
            f = self.cand_file[lo:hi]
            uf, inv = np.unique(f, return_inverse=True)
            fs = np.full(len(uf), -np.inf, dtype=np.float32)
            np.maximum.at(fs, inv, s)
            mine = fs[inv[t - lo]]
            out[n] = 1 + int((fs > mine).sum()) + int((fs == mine).sum()) - 1
        return out

    def parts(self, w, gate=None):
        """The three LAYER AGGREGATES per candidate: structure, lexical, name.

        Used by the Pareto diagnostic. Returning them separately is the only way
        to ask "is this candidate beaten on every axis at once", which is a
        question about the layers, not about the individual features."""
        gate = self.gate if gate is None else gate
        w = np.asarray(w, dtype=np.float32)
        conf = self.case_conf[self.cand_case] if gate == "conf" else None
        struct = np.zeros(self.n_cands, dtype=np.float32)
        if self.n_groups:
            row_s = self.rows @ w[:A.N_FEATURES]
            best = np.maximum.reduceat(row_s[self.pair_row], self.group_starts)
            np.maximum(best, 0.0, out=best)
            struct = np.bincount(self.group_cand, weights=best,
                                 minlength=self.n_cands).astype(np.float32)
            if conf is not None:
                struct = struct * (1.0 - conf)
        lex = self.cand_scalars[:, A.SCALAR_INDEX["lexical"]] * \
            w[A.N_FEATURES + A.SCALAR_INDEX["lexical"]]
        nam = self.cand_scalars[:, A.SCALAR_INDEX["name_sim"]] * \
            w[A.N_FEATURES + A.SCALAR_INDEX["name_sim"]]
        if conf is not None:
            nam = nam * conf
        return struct, lex, nam

    def metrics(self, w, cases=None, by_file=False) -> dict:
        cases = np.arange(self.n_cases) if cases is None else cases
        r = self.ranks(self.scores(w), cases, by_file)
        n = max(1, len(cases))
        return {
            "n": len(cases),
            "hit1": int((r <= 1).sum()),
            "hit5": int((r <= 5).sum()),
            "hit10": int((r <= 10).sum()),
            "hit20": int((r <= 20).sum()),
            "mrr": float(np.where(np.isfinite(r), 1.0 / np.maximum(r, 1), 0.0).sum() / n),
            "present": int(np.isfinite(r).sum()),
        }


def report(cache: Cache, w, title="", extra=""):
    lines = [f"\n{'=' * 72}", f"  {title}" if title else "", f"{'=' * 72}"]
    if cache.oracle:
        lines.append("  ORACLE INJECTION WAS ON WHEN THIS CACHE WAS BUILT.")
        lines.append("  Every number below is 'given the answer is in the "
                     "pool'. It is not localisation.")
    for label, sel in (("TRAIN", cache.train), ("TEST ", cache.test)):
        if not len(sel):
            continue
        fn = cache.metrics(w, sel, by_file=False)
        fl = cache.metrics(w, sel, by_file=True)
        pres = int(cache.case_present_capped[sel].sum())
        lines.append(
            f"\n  --- {label}  ({fn['n']} cases; retrieval had the target in "
            f"{pres}/{fn['n']}) ---")
        lines.append(f"    {'':10s} {'Hit@1':>10s} {'Hit@5':>10s} "
                     f"{'Hit@10':>10s} {'Hit@20':>10s} {'MRR':>8s}")
        for nm, m in (("function", fn), ("file", fl)):
            lines.append(
                f"    {nm:10s} "
                f"{m['hit1']:5d} {100 * m['hit1'] / max(1, m['n']):5.1f}% "
                f"{m['hit5']:4d} {100 * m['hit5'] / max(1, m['n']):5.1f}% "
                f"{m['hit10']:4d} {100 * m['hit10'] / max(1, m['n']):5.1f}% "
                f"{m['hit20']:4d} {100 * m['hit20'] / max(1, m['n']):5.1f}% "
                f"{m['mrr']:8.3f}")
        if pres < fn["n"]:
            lines.append(f"    the other {fn['n'] - pres} case(s) are counted "
                         f"as misses -- retrieval never returned the target, "
                         f"and no ranking recovers that")
    if extra:
        lines.append(extra)
    return "\n".join(lines)
