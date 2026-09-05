"""swe_run -- phase 1 + phase 2 over 300 SWE-bench Lite bugs, resumably.

    python swe_run.py --dir swe --repos D:/Aeve/swe_repos --out swe/swe.npz

WHY THIS EXISTS INSTEAD OF ONE features.py CALL

Every instance is its own repository AT ITS OWN COMMIT. Django alone appears a
hundred times at a hundred different commits, and phase 1's first stage is a
dictionary over the whole corpus. So the run is:

    group the cases by (repo, base_commit)
      -> git checkout that commit
      -> drop the in-process corpus cache, which is keyed on the ROOT PATH and
         would otherwise hand the next commit the previous commit's dictionary
      -> retrieval + alignment for that group -> one shard .npz
    merge every shard into the single cache the tuner reads

THE SHARDS ARE THE POINT. This is hours of work, one dictionary build per
commit, and it will be interrupted. A finished shard is never rebuilt, so a
second run picks up where the first stopped. Delete a shard to redo it.

THE SPLIT IS DECIDED ONCE, HERE, AND BY INSTANCE. Shards arrive grouped by
repository, so "the first 80%" would put whole projects in TRAIN and different
whole projects in TEST -- that measures cross-project transfer, which is a
different and much harder question than the one being asked. The split is a
hash of `instance_id`: stable across runs, independent of shard order, and the
same case lands on the same side every time.

    --limit N        only the first N cases (a smoke run: --limit 12)
    --repo NAME      only this repository (e.g. --repo pallets/flask)
    --no-resume      rebuild every shard
    --merge-only     skip the work, just merge what is already on disk
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import subprocess
import sys
import warnings
import time

import numpy as np

warnings.filterwarnings("ignore", category=SyntaxWarning)

HERE = os.path.dirname(os.path.abspath(__file__))
RANK = os.path.dirname(HERE) if os.path.basename(HERE) == "swe" else HERE
for p in (HERE, RANK, os.path.dirname(RANK), os.path.dirname(os.path.dirname(RANK))):
    if p not in sys.path:
        sys.path.insert(0, p)

import features as F                                           # noqa: E402
from errors import DataError                                   # noqa: E402


def _hms(sec):
    sec = int(max(0, sec))
    return (f"{sec // 3600}h{(sec % 3600) // 60:02d}m" if sec >= 3600
            else f"{sec // 60}m{sec % 60:02d}s" if sec >= 60 else f"{sec}s")


def _config(a, dirs, terms, idxs):
    """What a shard has to agree with to belong to the same run."""
    blob = json.dumps(
        [[(dirs.get(str(i)) or {}).get("dirs", []), terms.get(str(i), [])]
         for i in idxs], sort_keys=True).encode()
    return {"max_cands": a.max_cands, "max_funcs": a.max_funcs,
            "hop": a.hop, "inputs": hashlib.sha1(blob).hexdigest()[:12]}


def in_test(instance_id, frac=0.2):
    """Deterministic per-instance split. Not per-shard, not per-repo."""
    h = int(hashlib.sha1(instance_id.encode()).hexdigest()[:8], 16)
    return (h % 1000) < frac * 1000


def checkout(repos_dir, project, commit):
    path = os.path.join(repos_dir, project.replace("/", "__"))
    if not os.path.isdir(os.path.join(path, ".git")):
        return None, f"{path} is not a git checkout"
    for args in (["checkout", "--quiet", "--force", commit],
                 ["fetch", "--quiet", "origin", commit]):
        r = subprocess.run(["git", "-C", path] + args,
                           capture_output=True, text=True)
        if args[0] == "checkout" and r.returncode == 0:
            return path, ""
    r = subprocess.run(["git", "-C", path, "checkout", "--quiet", "--force",
                        commit], capture_output=True, text=True)
    if r.returncode != 0:
        return None, f"checkout {commit[:10]}: {r.stderr.strip()[:120]}"
    return path, ""


# --------------------------------------------------------------------------- #
def merge(shard_paths, out_path, test_frac=0.2):
    """Concatenate shards into one cache, renumbering every index.

    Every array in the file is an index into another array, so a merge is not
    a concatenation -- each shard's ids have to be shifted by what came before.
    `evaluate.Cache` also relies on two orderings, and both are preserved by
    appending shards whole: `cand_case` non-decreasing, and `pair_group`
    non-decreasing.
    """
    keys = ("rows", "pair_row", "pair_group", "group_cand", "cand_case",
            "cand_scalars", "cand_is_target", "cand_file", "cand_key",
            "case_present_raw", "case_present_capped", "case_pool",
            "case_guess_paths", "case_conf")
    acc = {k: [] for k in keys}
    ids = []                                    # instance_id per merged case
    off = collections.Counter()
    feature_names = None
    version = None

    for p in shard_paths:
        z = np.load(p, allow_pickle=True)
        version = int(z["version"])
        if feature_names is None:
            feature_names = z["feature_names"]
        n_case = len(z["case_pool"])
        n_cand = len(z["cand_case"])
        n_row = len(z["rows"])
        n_group = len(z["group_cand"])

        acc["rows"].append(z["rows"])
        acc["pair_row"].append(z["pair_row"] + off["row"])
        acc["pair_group"].append(z["pair_group"] + off["group"])
        acc["group_cand"].append(z["group_cand"] + off["cand"])
        acc["cand_case"].append(z["cand_case"] + off["case"])
        acc["cand_scalars"].append(z["cand_scalars"])
        acc["cand_is_target"].append(z["cand_is_target"])
        # File ids are per shard and only ever compared WITHIN a case, but two
        # shards must not share one or the file-level metric would fuse files
        # from different repositories.
        acc["cand_file"].append(z["cand_file"] + off["file"])
        acc["cand_key"].append(z["cand_key"])
        for k in ("case_present_raw", "case_present_capped", "case_pool",
                  "case_guess_paths", "case_conf"):
            acc[k].append(z[k] if k in z.files
                          else np.zeros(n_case, dtype=np.float32))
        ids.extend(list(json.load(open(p + ".ids", encoding="utf-8"))))

        off["row"] += n_row
        off["group"] += n_group
        off["cand"] += n_cand
        off["case"] += n_case
        off["file"] += (int(z["cand_file"].max()) + 1) if n_cand else 0

    out = {k: (np.concatenate(v) if v else np.zeros(0)) for k, v in acc.items()}
    split = np.array([1 if in_test(i, test_frac) else 0 for i in ids],
                     dtype=np.int8)
    np.savez_compressed(
        out_path, version=np.int32(version), feature_names=feature_names,
        case_split=split, oracle=np.bool_(False),
        case_instance=np.array(ids, dtype=object), **out)
    n = len(ids)
    print(f"\n  merged {len(shard_paths)} shard(s) -> {out_path}  "
          f"({os.path.getsize(out_path) / 1e6:.1f} MB)")
    print(f"  {n} cases   train {int((split == 0).sum())}   "
          f"test {int((split == 1).sum())}")
    print(f"  RETRIEVAL PRESENT (raw)     "
          f"{int(out['case_present_raw'].sum())}/{n}")
    print(f"  RETRIEVAL PRESENT (capped)  "
          f"{int(out['case_present_capped'].sum())}/{n}"
          + ("   <-- the cut is losing answers"
             if out["case_present_capped"].sum() < out["case_present_raw"].sum()
             else ""))
    print(f"\n  THE CAPPED NUMBER IS THE CEILING. No weight the tuner finds "
          f"can rank a\n  function that phase 1 never returned, so read it "
          f"before any Hit@k.")
    return out_path


# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dir", required=True,
                    help="the folder swe_prep.py wrote (cases/symptoms/"
                         "intents/terms/dirs)")
    ap.add_argument("--repos", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--shards", default="")
    ap.add_argument("--max-cands", type=int, default=900,
                    help="how many candidates survive into the cache. At 300, "
                         "44 of 241 targets that retrieval HAD were thrown "
                         "away here -- the ceiling went 66%% -> 47.7%% on the "
                         "cut alone.")
    ap.add_argument("--hop", type=float, default=0.5)
    ap.add_argument("--max-funcs", type=int, default=3000,
                    help="the retrieval cap inside candidate_functions. 900 is "
                         "2.4%% of sympy's 37,329 functions, and a full pool "
                         "cost 34 of 241 targets outright.")
    ap.add_argument("--test-frac", type=float, default=0.2)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--repo", default="")
    ap.add_argument("--no-resume", action="store_true")
    ap.add_argument("--merge-only", action="store_true")
    ap.add_argument("--allow-missing-intents", type=int, default=0)
    a = ap.parse_args()

    d = a.dir
    out = a.out or os.path.join(d, "swe.npz")
    shard_dir = a.shards or os.path.join(d, "shards")
    os.makedirs(shard_dir, exist_ok=True)

    cases, symptoms, intents = F.load_dataset(
        os.path.join(d, "cases.json"), os.path.join(d, "symptoms.json"),
        os.path.join(d, "intents.json"))
    terms = json.load(open(os.path.join(d, "terms.json"), encoding="utf-8"))
    dirs = json.load(open(os.path.join(d, "dirs.json"), encoding="utf-8"))
    if a.limit:
        cases = cases[:a.limit]
    if a.repo:
        keep = {i for i, c in enumerate(cases) if c["project"] == a.repo}
        cases = [c for i, c in enumerate(cases) if i in keep]
        symptoms = [s for i, s in enumerate(symptoms) if i in keep]
        intents = {i: v for i, v in intents.items() if i in keep}
        terms = {k: v for k, v in terms.items() if int(k) in keep}
        dirs = {k: v for k, v in dirs.items() if int(k) in keep}
        # the subset keeps ORIGINAL indices, so remap them to 0..n-1
        order = sorted(keep)
        remap = {o: n for n, o in enumerate(order)}
        intents = {remap[i]: v for i, v in intents.items()}
        terms = {str(remap[int(k)]): v for k, v in terms.items()}
        dirs = {str(remap[int(k)]): v for k, v in dirs.items()}

    groups = collections.OrderedDict()
    for i, c in enumerate(cases):
        groups.setdefault((c["project"], c["base_commit"]), []).append(i)
    print(f"  {len(cases)} cases in {len(groups)} (repo, commit) group(s)")

    shard_paths, failed = [], []
    if not a.merge_only:
        t0 = time.perf_counter()
        for k, (key, idxs) in enumerate(groups.items(), 1):
            project, commit = key
            name = f"{project.replace('/', '__')}__{commit[:10]}.npz"
            path = os.path.join(shard_dir, name)
            if os.path.isfile(path) and not a.no_resume:
                shard_paths.append(path)
                continue
            done = k - 1
            eta = ((time.perf_counter() - t0) / done * (len(groups) - done)
                   if done else 0)
            print(f"\n{'=' * 72}\n  [{k}/{len(groups)}] {project} @ "
                  f"{commit[:10]}   {len(idxs)} case(s)"
                  + (f"   eta {_hms(eta)}" if eta else ""))
            root, err = checkout(a.repos, project, commit)
            if err:
                print(f"  SKIPPED: {err}")
                failed.append((project, commit, err))
                continue

            # The corpus cache is keyed on the root PATH, and the path does not
            # change when the commit does. Without this the second commit of a
            # repository silently reuses the first one's dictionary.
            try:
                import thinking.web_locator as WL                # noqa: F401
            except Exception:                                    # noqa: BLE001
                import web_locator as WL                         # type: ignore
            WL._WEB_CACHE.clear()

            sub_cases = [cases[i] for i in idxs]
            sub_syms = [symptoms[i] for i in idxs]
            sub_int = {n: intents[i] for n, i in enumerate(idxs) if i in intents}
            sub_terms = {n: terms.get(str(i), []) for n, i in enumerate(idxs)}
            sub_dirs = {n: (dirs.get(str(i)) or {}).get("dirs", [])
                        for n, i in enumerate(idxs)}
            retrieve = F.default_retriever(
                lambda _c, _r=root: _r, max_funcs=a.max_funcs, hop=a.hop,
                terms_of=lambda c: sub_terms.get(c["_id"], []),
                dirs_of=lambda c: sub_dirs.get(c["_id"], []))
            for n, c in enumerate(sub_cases):
                c["_id"] = n

            try:
                F.build(sub_cases, sub_int, sub_syms, retrieve, path,
                        max_cands=a.max_cands, oracle=False, split_at=None,
                        strict=True, allow_missing_intents=a.allow_missing_intents,
                        # A single commit contributes a handful of cases; the
                        # degeneracy check is a statement about the WHOLE flow
                        # corpus and is made once, in swe_prep's audit.
                        min_distinct=0.0)
            except DataError as ex:
                print(f"  SKIPPED: {ex}")
                failed.append((project, commit, str(ex)[:160]))
                continue
            json.dump([cases[i]["instance_id"] for i in idxs],
                      open(path + ".ids", "w", encoding="utf-8"))
            #: THE CONFIGURATION THAT PRODUCED THIS SHARD, STORED BESIDE IT.
            #: Shards are resumed by filename alone, so a caps change or a new
            #: dirs.json silently mixes two configurations into one cache and
            #: the number that comes out belongs to neither run. A `rmdir`
            #: that failed (PowerShell does not take `/s /q`) is all it takes.
            json.dump(_config(a, dirs, terms, idxs),
                      open(path + ".cfg", "w", encoding="utf-8"))
            shard_paths.append(path)
    else:
        for key in groups:
            project, commit = key
            p = os.path.join(shard_dir,
                             f"{project.replace('/', '__')}__{commit[:10]}.npz")
            if os.path.isfile(p):
                shard_paths.append(p)

    if not shard_paths:
        raise SystemExit("  no shards -- nothing to merge")

    seen = collections.Counter()
    for p in shard_paths:
        c = p + ".cfg"
        seen[json.dumps(json.load(open(c, encoding="utf-8")), sort_keys=True)
             if os.path.isfile(c) else "(no .cfg -- written before this check)"] += 1
    if len(seen) > 1:
        print(f"\n{'!' * 72}")
        print("  MIXED SHARDS. These were not all produced by the same "
              "configuration, so\n  merging them gives a number that belongs "
              "to no run at all:")
        for cfg, k in seen.most_common():
            print(f"      {k:4d} shard(s)  {cfg}")
        print("  Delete the shard folder and rebuild. In PowerShell that is:")
        print("      Remove-Item -Recurse -Force Aeve_web\\rank\\swe\\shards")
        print(f"{'!' * 72}")
        raise SystemExit(2)
    merge(shard_paths, out, a.test_frac)
    if failed:
        print(f"\n  {len(failed)} group(s) produced no shard:")
        for project, commit, err in failed[:20]:
            print(f"      {project} @ {commit[:10]}  {err}")
        print("  Those cases are ABSENT from the merged cache -- the "
              "denominator below\n  is the cases that ran, not the 300.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
