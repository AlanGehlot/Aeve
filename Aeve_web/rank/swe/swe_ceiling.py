"""swe_ceiling -- WHERE the 126 unreachable cases were lost. No retrieval.

    python swe_ceiling.py --dir swe --repos D:/Aeve/swe_repos

The tuner says 47.7%: 126 of 241 targets are not in the candidate pool, so no
weight vector can ever rank them. That is one number covering three completely
different failures, which need three different fixes:

  A  THE GATE EXCLUDED IT      the target's file is not under any directory
                               dirs.json admitted. Retrieval never looked.
                               -> widen the gate (--depth 1, more --keep), or
                                  use a model for the pick instead of overlap

  B  THE POOL WAS FULL         the file was inside the gate and retrieval came
                               back with a FULL pool -- so it saw the file and
                               the target lost a scoring race against hundreds
                               of others.
                               -> raise the caps, and narrow the expansion: a
                                  hundred query terms fill the pool with
                                  near-ties before the target arrives

  C  THE SEAM NEVER REACHED IT the file was in the gate, the pool was NOT full
                               -- there was room -- and the function still did
                               not come back.
                               -> that is the english -> identifier seam, and
                                  it is the expensive one to fix

WHAT "FULL" MEANS, AND WHY THE FIRST VERSION OF THIS SCRIPT GOT IT WRONG.
`case_pool` in the npz is recorded AFTER the `--max-cands` cut, so it can never
exceed it; testing it against 900 (the retrieval cap inside web_locator) meant
bucket B could never fire and every full-pool miss was miscounted as a seam
failure. Caches written from now on also carry `case_pool_raw`, the pool BEFORE
the cut, which separates the two caps properly. For an older cache this falls
back to comparing against the largest pool seen, which detects "the cut was
saturated" but cannot see the 900 above it -- and says so.

A and B are cheap. If most of the 126 are A, the run is worth redoing today.

This reads cases.json, dirs.json and the npz. It opens no repository file and
runs no retrieval, so it takes seconds.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import sys
import warnings

import numpy as np

warnings.filterwarnings("ignore", category=SyntaxWarning)


def under(rel, dirs):
    d = os.path.dirname(rel)
    for x in dirs:
        if x == "":
            if "/" not in rel:
                return True
        elif d == x or d.startswith(x + "/"):
            return True
    return False


def _optional(path, what):
    """Missing inputs are a fact to state, not a traceback.

    These files can be absent because step 3 was re-run and has not finished,
    or because they were deleted before a rebuild. The diagnosis still works
    without them, but it is then NOT the run that produced the shards, so it
    says so instead of quietly analysing a different configuration.
    """
    if os.path.isfile(path):
        return json.load(open(path, encoding="utf-8")), True
    print(f"  WARNING: {os.path.basename(path)} is missing, so {what}.")
    print(f"           This diagnosis is therefore NOT identical to the run "
          f"that wrote the shards.\n")
    return {}, False


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dir", required=True)
    ap.add_argument("--npz", default="")
    ap.add_argument("--shards", default="",
                    help="read the shard folder instead of the merged npz, so "
                         "this works WHILE step 4 is still running. Defaults "
                         "to <dir>/shards when the merged npz is missing.")
    ap.add_argument("--out", default="")
    a = ap.parse_args()

    d = a.dir
    cases = json.load(open(os.path.join(d, "cases.json"), encoding="utf-8"))
    dirs, have_dirs = _optional(os.path.join(d, "dirs.json"),
                                "bucket A cannot be told from B or C")
    terms, _ = _optional(os.path.join(d, "terms.json"), "term counts are 0")
    merged = a.npz or os.path.join(d, "swe.npz")
    shard_dir = a.shards or os.path.join(d, "shards")
    if a.shards or not os.path.isfile(merged):
        #: MID-RUN. Every finished shard already carries its own answer, so
        #: there is no reason to wait three hours for the merge to find out
        #: which of the three failures you have.
        ids, raw_l, cap_l, pool_l, rawpool_l = [], [], [], [], []
        files = sorted(f for f in os.listdir(shard_dir) if f.endswith(".npz"))
        for f in files:
            p = os.path.join(shard_dir, f)
            if not os.path.isfile(p + ".ids"):
                continue
            zz = np.load(p, allow_pickle=True)
            ids.extend(json.load(open(p + ".ids", encoding="utf-8")))
            raw_l.append(zz["case_present_raw"])
            cap_l.append(zz["case_present_capped"])
            pool_l.append(zz["case_pool"])
            if "case_pool_raw" in zz.files:
                rawpool_l.append(zz["case_pool_raw"])
        raw = np.concatenate(raw_l) if raw_l else np.zeros(0, bool)
        capped = np.concatenate(cap_l) if cap_l else np.zeros(0, bool)
        pool = np.concatenate(pool_l) if pool_l else np.zeros(0, int)
        raw_pool = (np.concatenate(rawpool_l)
                    if len(rawpool_l) == len(pool_l) and rawpool_l else None)
        print(f"  reading {len(files)} shard(s) from {shard_dir} "
              f"-- {len(ids)} case(s) finished so far")
    else:
        z = np.load(merged, allow_pickle=True)
        ids = list(z["case_instance"])
        raw = z["case_present_raw"]
        capped = z["case_present_capped"]
        pool = z["case_pool"]
        raw_pool = z["case_pool_raw"] if "case_pool_raw" in z.files else None
    if raw_pool is not None and len(raw_pool):
        full = int(raw_pool.max())
        pool = raw_pool
        note = f"pool_raw (before the --max-cands cut); full = {full}"
    else:
        full = int(pool.max()) if len(pool) else 0
        note = (f"pool AFTER the --max-cands cut; full = {full}. This cache "
                f"predates case_pool_raw,\n  so a target buried under the 900 "
                f"retrieval cap cannot be told from one buried\n  under the "
                f"cut -- both land in B. Rebuild to separate them.")
    print(f"  reading: {note}")
    by_id = {c["instance_id"]: (i, c) for i, c in enumerate(cases)}

    kinds = collections.Counter()
    by_repo = collections.defaultdict(collections.Counter)
    lost_gate, lost_cap = [], []

    for n, iid in enumerate(ids):
        if iid not in by_id:
            kinds["case not in cases.json (stale shard)"] += 1
            continue
        ci, c = by_id[iid]
        proj = c["project"]
        gate = (dirs.get(str(ci)) or {}).get("dirs", [])
        if raw[n]:
            kinds["PRESENT"] += 1
            by_repo[proj]["present"] += 1
            continue
        if not have_dirs:
            kinds["? gate unknown (dirs.json missing)"] += 1
            by_repo[proj]["gate"] += 0
            continue
        if gate and not under(c["file"], gate):
            kinds["A  gate excluded the target's file"] += 1
            by_repo[proj]["gate"] += 1
            lost_gate.append({"instance_id": iid, "file": c["file"],
                              "qname": c["qname"], "gate": gate,
                              "terms": len(terms.get(str(ci), []))})
        elif int(pool[n]) >= full:
            kinds[f"B  pool was FULL ({full}), target lost the race"] += 1
            by_repo[proj]["cap"] += 1
            lost_cap.append({"instance_id": iid, "file": c["file"],
                             "qname": c["qname"], "pool": int(pool[n]),
                             "terms": len(terms.get(str(ci), []))})
        else:
            kinds["C  in the gate, pool not full, still not returned"] += 1
            by_repo[proj]["seam"] += 1

    n = len(ids)
    print(f"\n{'=' * 72}\n  WHERE THE CEILING COMES FROM  ({n} cases)\n{'=' * 72}")
    for k, v in kinds.most_common():
        print(f"    {k:48s} {v:5d}   {100 * v / max(1, n):5.1f}%")
    lost_cut = int((raw & ~capped).sum())
    if lost_cut:
        print(f"\n    ...and {lost_cut} case(s) were found by retrieval and then "
              f"dropped by the\n    top-N cut in features.py. Those are free: "
              f"raise --max-cands and rerun step 4.")

    print(f"\n  BY REPOSITORY (present / gate / cap / seam)")
    for proj, c in sorted(by_repo.items(), key=lambda kv: -sum(kv[1].values())):
        tot = sum(c.values())
        print(f"    {proj:32s} {tot:4d}   "
              f"{c['present']:4d} / {c['gate']:4d} / {c['cap']:4d} / {c['seam']:4d}")

    print(f"\n  WHAT TO DO")
    if kinds["A  gate excluded the target's file"] > n * 0.05:
        print("    GATE: rebuild dirs.json with a bigger --keep (12) at the "
              "SAME --depth 2.")
        print("    Do NOT reach for --depth 1 on a big package. `django/db` "
              "-> `django` is\n    not a wider gate, it is no gate at all: "
              "every file in the project is\n    admitted, the pool "
              "saturates, and an A failure just becomes a B one.")
    if kinds[f"B  pool was FULL ({full}), target lost the race"] > n * 0.05:
        print("    CAP: raise --max-funcs (the retrieval cap, was 900) and "
              "--max-cands (the\n    cut, was 300) together. Raising only the "
              "cut keeps a pool that was\n    already full of the wrong "
              "functions.")
        print("    Then look at the query expansion. A hundred-plus terms on a "
              "40,000 token\n    dictionary fills any pool with near-ties "
              "before the target arrives, and a\n    bigger pool only buys "
              "more of them.")
    if kinds["C  in the gate, pool not full, still not returned"] > n * 0.05:
        print("    SEAM: the report's English never reached the identifiers "
              "this repo uses.\n    No cap or gate change touches these -- "
              "this is the expensive one, and it\n    is the honest floor of "
              "the architecture.")

    if a.out:
        json.dump({"counts": dict(kinds), "lost_to_gate": lost_gate[:200],
                   "lost_to_cap": lost_cap[:200]},
                  open(a.out, "w", encoding="utf-8"), indent=1)
        print(f"\n  wrote {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
