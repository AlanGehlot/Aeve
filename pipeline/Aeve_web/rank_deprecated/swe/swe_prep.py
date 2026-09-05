"""swe_prep -- turn SWE-bench Lite into the three files phase 1 and 2 consume.

    python swe_prep.py --dataset D:/SWE-bench-main/swe_lite_tests.json \
                       --repos   D:/Aeve/swe_repos \
                       --intents D:/Aeve/swe_lite_intents.json \
                       --out-dir D:/Aeve/Aeve_web/rank/swe

WHAT COMES OUT

    cases.json      instance_id, project, base_commit, file, qname
    symptoms.json   the issue text the reporter actually wrote
    intents.json    the fast model's flow, RE-KEYED to the case index
    report.json     every instance that was dropped, and why
    flow_audit.txt  how much of the flow file is real and how much is filler

WHY THE RE-KEY IS NOT OPTIONAL

`swe_lite_intents.json` was merged from fifteen batches of twenty, and every
batch numbers its entries 0..19, so the `id` field repeats fifteen times. What
actually identifies an entry is its POSITION in the merged list, which is its
row in the dataset. Meanwhile the case list drops instances (a patch with no
enclosing pre-image function, a patch touching several functions, a repository
that will not check out), so case index != dataset row.

Joining those two by `id` would silently pair a Django flow with a SymPy bug
for most of the file. Here the join goes through `instance_id`, and any case
left without a flow is reported rather than defaulted.

THE TARGET COMES FROM THE GOLD PATCH, AND THE PATCH IS NEVER SHOWN DOWNSTREAM.
`dataset_swe.enclosing_functions` reads it; the symptom the ranker sees is the
issue text alone.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import sys
import warnings

warnings.filterwarnings("ignore", category=SyntaxWarning)

#: swe/ -> rank/ -> Aeve_web/ -> D:\Aeve. `dataset_swe` is in rank/ and
#: `c2e_web` is at the repository root, so all four have to be reachable no
#: matter what the working directory is.
HERE = os.path.dirname(os.path.abspath(__file__))
_up = HERE
for _ in range(4):
    if _up not in sys.path:
        sys.path.insert(0, _up)
    _up = os.path.dirname(_up)

import dataset_swe as DS                                       # noqa: E402


def audit_flows(flows):
    """Say plainly how much of this file is a real answer.

    A generator that emits `f0/f1/f2` for the names and `path 1` for the note
    is not a triage model reading an issue, and a run built on it measures the
    lexical layer with a constant bolted to the side. That happened once at
    345 cases and was not noticed for a long time, so it is checked here and
    printed where it cannot be missed.
    """
    n = len(flows)
    struct = collections.Counter(
        json.dumps(f.get("paths"), sort_keys=True) for f in flows)
    names = collections.Counter(tuple(f.get("possible_names") or ()) for f in flows)
    notes = collections.Counter(
        (p.get("note") or "").strip().lower()
        for f in flows for p in (f.get("paths") or ()))
    placeholder = sum(
        1 for f in flows
        if all(str(x).lower().lstrip("_") in
               ("f0", "f1", "f2", "f3", "func", "process", "execute", "run",
                "helper", "main", "handler")
               or str(x).lower().startswith(("func_", "helper_", "f_"))
               for x in (f.get("possible_names") or ["?"])))
    lines = [
        f"  flows                {n}",
        f"  distinct structures  {len(struct)}  "
        f"(largest identical block: {struct.most_common(1)[0][1]})",
        f"  distinct name lists  {len(names)}",
        f"  entries whose names are ALL placeholders   {placeholder}",
    ]
    top = [f"{k or '(empty)'}x{v}" for k, v in notes.most_common(4)]
    lines.append(f"  most common path notes  {', '.join(top)}")
    if placeholder or struct.most_common(1)[0][1] > n * 0.05:
        lines.append("")
        lines.append("  WARNING: part of this file is generator filler, not a "
                     "model reading an issue.")
        lines.append("  Those cases score on the lexical and name layers only "
                     "-- the structural layer")
        lines.append("  is being fed a constant for them, which is exactly how "
                     "345 identical intents")
        lines.append("  went unnoticed. Regenerate them before believing any "
                     "structural weight.")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dataset", required=True,
                    help="swe_lite_tests.json (300 rows, dataset order)")
    ap.add_argument("--repos", required=True, help="the clone cache")
    ap.add_argument("--intents", default="",
                    help="swe_lite_intents.json -- joined BY POSITION to the "
                         "dataset rows, then re-keyed to the case index")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()

    try:
        import c2e_web as W
        func_map = (W.polyglot_func_map if hasattr(W, "polyglot_func_map")
                    else None)
        fm = ((lambda src: W.polyglot_func_map(src, "x.py")) if func_map
              else W.func_map)
    except Exception as ex:                                    # noqa: BLE001
        raise SystemExit(f"  need c2e_web on the path ({ex})")

    rows = json.load(open(a.dataset, encoding="utf-8"))
    if a.limit:
        rows = rows[:a.limit]
    print(f"  {len(rows)} instances")

    flow_of = {}
    if a.intents:
        flows = json.load(open(a.intents, encoding="utf-8"))
        if len(flows) != len(rows):
            print(f"  NOTE: {len(flows)} flows for {len(rows)} rows -- joining "
                  f"the first {min(len(flows), len(rows))} by position")
        for row, flow in zip(rows, flows):
            flow_of[row["instance_id"]] = flow

    os.makedirs(a.out_dir, exist_ok=True)
    cases, symptoms, intents = [], [], []
    skipped = collections.Counter()
    notes, no_flow = [], []

    for i, inst in enumerate(rows, 1):
        iid = inst["instance_id"]
        if i % 25 == 0 or i == 1:
            print(f"  [{i}/{len(rows)}] {iid}", flush=True)
        root, err = DS.ensure_repo(a.repos, inst["repo"], inst["base_commit"])
        if err:
            skipped["repo"] += 1
            notes.append(f"{iid}: {err}")
            continue
        deleted, inserted = DS.patch_targets(inst.get("patch") or "")
        targets, why = DS.enclosing_functions(root, deleted, inserted, fm)
        if not targets:
            skipped["no_target"] += 1
            notes.append(f"{iid}: {'; '.join(why) or 'no python target'}")
            continue
        if len(targets) > 1:
            # A patch touching several functions has no single right answer at
            # rank 1. Keeping the first would score the rest as failures.
            skipped["multi"] += 1
            notes.append(f"{iid}: patch touches {len(targets)} functions")
            continue
        rel, fn = targets[0]
        idx = len(cases)
        cases.append({"instance_id": iid, "project": inst["repo"],
                      "base_commit": inst["base_commit"],
                      "file": rel, "qname": fn})
        symptoms.append({"id": idx, "symptom": inst.get("problem_statement", "")})
        f = flow_of.get(iid)
        if f is None:
            no_flow.append(iid)
        else:
            f = dict(f)
            f["id"] = idx                       # RE-KEYED to the case index
            f["instance_id"] = iid
            intents.append(f)

    n = len(cases)
    for name, obj in (("cases.json", cases), ("symptoms.json", symptoms),
                      ("intents.json", intents)):
        json.dump(obj, open(os.path.join(a.out_dir, name), "w",
                            encoding="utf-8"), indent=1)

    audit = audit_flows(intents) if intents else "  no flows"
    open(os.path.join(a.out_dir, "flow_audit.txt"), "w",
         encoding="utf-8").write(audit + "\n")
    json.dump({"instances": len(rows), "cases": n, "skipped": dict(skipped),
               "no_flow": no_flow, "notes": notes[:300]},
              open(os.path.join(a.out_dir, "report.json"), "w"), indent=1)

    by_repo = collections.Counter(c["project"] for c in cases)
    print(f"\n{'=' * 70}")
    print(f"  {n} usable cases from {len(rows)} instances")
    print(f"  dropped: {skipped['no_target']} with no enclosing pre-image "
          f"function, {skipped['multi']} multi-function patches, "
          f"{skipped['repo']} checkout failures")
    for repo, k in by_repo.most_common():
        print(f"      {repo:32s} {k:4d}")
    if no_flow:
        print(f"  {len(no_flow)} cases have NO FLOW and will be refused by "
              f"features.py unless --allow-missing-intents is raised")
    print(f"\n  --- FLOW AUDIT ---")
    print(audit)
    print(f"\n  wrote {a.out_dir}\\cases.json, symptoms.json, intents.json, "
          f"report.json, flow_audit.txt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
