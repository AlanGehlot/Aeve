"""dataset_swe -- a bug dataset made of REAL bugs, for the ranker to be tested on.

WHY THE OLD DATASET COULD NOT ANSWER THE QUESTION

`dataset_builder.py` sampled 345 intact, working functions -- `len(body) > 2`
and nothing else -- and had a model invent a symptom for each. Nothing was
mutated, there was no patch, and every "bug" was a function that does exactly
what it was written to do. It measures whether the engine can find a function
from a vague description, which is worth measuring and is NOT bug localisation,
and it cannot be compared with anything reported on SWE-bench.

WHAT MAKES A CASE HERE

A SWE-bench instance is a real issue, a real repository at the commit BEFORE
the fix, and the maintainer's real patch. The pre-image is therefore genuinely
buggy code -- nobody synthesised it -- and the patch says exactly which function
had to change. So:

    symptom  = the issue text a user actually wrote
    corpus   = the repository at base_commit, bug present
    target   = the function the gold patch modifies

Two shapes of patch, and the second is the one that gets dropped by tools that
do not think about it:

  MODIFYING   the patch has `-` lines. Those line numbers exist in the
              pre-image, so the enclosing function is read straight off them.

  INSERT-ONLY the patch only ADDS lines. There is no pre-image line to point
              at -- but the insertion still lands INSIDE a function, and that
              function exists in the pre-image and is what a ranker has to
              return. The added lines are spliced back into the pre-image file
              and the enclosing function is read off the result. That is the
              definition of where the code lands, not an estimate.

              An insertion that creates a NEW top-level function has no
              enclosing function in the pre-image; those cases are excluded and
              counted, because asking a ranker to retrieve a function that does
              not exist yet is not a fair question.

WHAT THIS DOES NOT CLAIM

The target is the function a correct fix must touch. Ranking it first is
localisation, not repair, and the numbers this produces are not resolve rates.

    python dataset_swe.py --repos D:/swe_repos --out-dir swebench/
    #   -> cases.json, symptoms.json, intent_prompts.jsonl, report
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def patch_targets(patch: str):
    """-> (deleted, inserted) per file.

      deleted   {file: {pre-image line numbers the patch removes or replaces}}
      inserted  {file: [(pos, [added lines])]}  `pos` is the 1-based pre-image
                line the run is inserted BEFORE.

    A `+` consumes nothing on the old side, so consecutive additions share one
    insertion point and group into a single run.
    """
    deleted, inserted = {}, {}
    cur, old, in_hunk = None, 0, False
    for ln in patch.splitlines():
        if ln.startswith("--- "):
            continue
        if ln.startswith("+++ "):
            in_hunk = False
            p = ln[4:].strip()
            cur = p[2:] if p.startswith("b/") else p
            deleted.setdefault(cur, set())
            inserted.setdefault(cur, [])
            continue
        if HUNK.match(ln):
            in_hunk = True
            old = int(HUNK.match(ln).group(1))
            continue
        if cur is None or not in_hunk:
            continue
        if ln.startswith("-"):
            deleted[cur].add(old)
            old += 1
        elif ln.startswith("+"):
            run = inserted[cur]
            if run and run[-1][0] == old:
                run[-1][1].append(ln[1:])
            else:
                run.append((old, [ln[1:]]))
        else:
            old += 1
    return deleted, inserted


def enclosing_functions(root, deleted, inserted, func_map):
    """-> ([(rel, function)], reason) -- what the patch actually touches.

    `func_map(lines) -> {index: name}` is injected so this stays independent of
    which implementation is in use (the indentation walk, or the tree-sitter
    one). Reads the pre-image from disk: the repo is checked out at
    base_commit, so the file on disk IS the pre-image.
    """
    out, reasons = [], []
    for rel in sorted(set(deleted) | set(inserted)):
        if not rel.endswith(".py"):
            continue
        path = os.path.join(root, rel.replace("/", os.sep))
        try:
            src = open(path, encoding="utf-8", errors="replace").read().splitlines()
        except OSError:
            reasons.append(f"{rel}: not in the pre-image")
            continue

        lines = deleted.get(rel) or set()
        if lines:
            m = func_map(src)
            for one in sorted(lines):
                fn = m.get(one - 1, "")
                if fn and (rel, fn) not in out:
                    out.append((rel, fn))
            continue

        runs = inserted.get(rel) or []
        if not runs:
            continue
        pre_names = set(func_map(src).values())
        spliced, marks, off = list(src), [], 0
        for pos, added in sorted(runs):
            at = max(0, min(len(spliced), pos - 1 + off))
            spliced[at:at] = added
            marks.append((at, len(added)))
            off += len(added)
        after = func_map(spliced)
        found = False
        for at, n in marks:
            for k in range(at, at + n):
                fn = after.get(k, "")
                # A function the pre-image did not have is one this patch
                # CREATES. Nothing in the corpus can be retrieved for it.
                if fn and fn in pre_names:
                    if (rel, fn) not in out:
                        out.append((rel, fn))
                    found = True
        if not found:
            reasons.append(f"{rel}: insertion has no enclosing pre-image function")
    return out, reasons


def ensure_repo(cache, repo, commit):
    name = repo.replace("/", "__")
    path = os.path.join(cache, name)
    if not os.path.isdir(os.path.join(path, ".git")):
        os.makedirs(cache, exist_ok=True)
        print(f"    cloning {repo} (full clone -- django/sympy are ~1GB)",
              flush=True)
        r = subprocess.run(["git", "clone", "--quiet",
                            f"https://github.com/{repo}.git", path])
        if r.returncode:
            return None, f"clone failed ({r.returncode})"
    r = subprocess.run(["git", "-C", path, "checkout", "--quiet", "--force",
                        commit], capture_output=True, text=True)
    if r.returncode:
        subprocess.run(["git", "-C", path, "fetch", "--quiet", "origin", commit],
                       capture_output=True, text=True)
        r = subprocess.run(["git", "-C", path, "checkout", "--quiet", "--force",
                            commit], capture_output=True, text=True)
        if r.returncode:
            return None, f"checkout {commit[:10]} failed"
    return path, None


INTENT_SYS = """\
A user filed the bug report below against a codebase you cannot see.

Guess the shape of the function that contains the bug. Do not guess what the \
fix is -- only what the buggy function looks like.

Return JSON only:
{"possible_names": ["...", "..."],
 "name_confidence": 0.0,
 "flow_pseudo_code": "def f(...):\\n    ..."}

  possible_names    identifiers the function might plausibly be called.
  name_confidence   0.0 if the report gives you no idea what anything is
                    called, 1.0 if it names the function outright. This is
                    read literally: it decides how much the ranker trusts the
                    name against the structure.
  flow_pseudo_code  ordinary Python showing the CONTROL AND DATA FLOW you
                    expect -- the calls, the branches, the try/except, what is
                    returned. Names do not matter; the shape does. Write %x% \
for a value you cannot name."""


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dataset", default="princeton-nlp/SWE-bench_Lite")
    ap.add_argument("--split", default="test")
    ap.add_argument("--json", default="", help="local instances instead of HuggingFace")
    ap.add_argument("--repos", required=True, help="clone cache directory")
    ap.add_argument("--out-dir", default="swebench")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--test-frac", type=float, default=0.15)
    a = ap.parse_args()

    try:
        import c2e_web as W
        func_map = (lambda src: W.polyglot_func_map(src, "x.py")
                    if hasattr(W, "polyglot_func_map") else W.func_map(src))
    except Exception as ex:                                   # noqa: BLE001
        raise SystemExit(f"  need c2e_web on the path ({ex})")

    if a.json:
        raw = open(a.json, encoding="utf-8").read().strip()
        rows = (json.loads(raw) if raw.startswith("[")
                else [json.loads(l) for l in raw.splitlines() if l.strip()])
        rows = [r.get("row", r) for r in rows]
    else:
        try:
            from datasets import load_dataset
        except ImportError:
            raise SystemExit("  pip install datasets, or pass --json")
        print(f"  loading {a.dataset}[{a.split}]", flush=True)
        rows = list(load_dataset(a.dataset, split=a.split))
    if a.limit:
        rows = rows[:a.limit]
    rows.sort(key=lambda r: (r.get("repo") or "", r.get("base_commit") or ""))

    os.makedirs(a.out_dir, exist_ok=True)
    cases, symptoms, prompts = [], [], []
    skipped = {"no_target": 0, "repo": 0, "multi": 0}
    notes = []
    t0 = time.perf_counter()

    for i, inst in enumerate(rows, 1):
        iid = inst.get("instance_id", f"row{i}")
        print(f"  [{i}/{len(rows)}] {iid}", flush=True)
        root, err = ensure_repo(a.repos, inst["repo"], inst["base_commit"])
        if err:
            skipped["repo"] += 1
            notes.append(f"{iid}: {err}")
            continue
        deleted, inserted = patch_targets(inst.get("patch") or "")
        targets, why = enclosing_functions(root, deleted, inserted, func_map)
        if not targets:
            skipped["no_target"] += 1
            notes.append(f"{iid}: {'; '.join(why) or 'no python target'}")
            continue
        if len(targets) > 1:
            # A multi-function patch has no single right answer at rank 1.
            # Keeping the first would silently score the others as failures.
            skipped["multi"] += 1
            notes.append(f"{iid}: patch touches {len(targets)} functions")
            continue
        rel, fn = targets[0]
        idx = len(cases)
        cases.append({"instance_id": iid, "project": inst["repo"],
                      "base_commit": inst["base_commit"],
                      "file": rel, "qname": fn})
        symptoms.append({"id": idx, "symptom": inst.get("problem_statement", "")})
        prompts.append({"id": idx, "instance_id": iid, "system": INTENT_SYS,
                        "user": inst.get("problem_statement", "")})

    n = len(cases)
    split_at = max(1, int(n * (1 - a.test_frac)))
    for p, obj in (("cases.json", cases), ("symptoms.json", symptoms)):
        json.dump(obj, open(os.path.join(a.out_dir, p), "w", encoding="utf-8"),
                  indent=1)
    with open(os.path.join(a.out_dir, "intent_prompts.jsonl"), "w",
              encoding="utf-8") as fh:
        for r in prompts:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    json.dump({"split_at": split_at, "train": split_at, "test": n - split_at,
               "skipped": skipped, "notes": notes[:200]},
              open(os.path.join(a.out_dir, "report.json"), "w"), indent=1)

    print(f"\n{'=' * 70}")
    print(f"  {n} usable cases from {len(rows)} instances "
          f"({_hms(time.perf_counter() - t0)})")
    print(f"    train {split_at}   test {n - split_at}   (--split-at {split_at})")
    print(f"  skipped: {skipped['no_target']} no enclosing pre-image function, "
          f"{skipped['multi']} multi-function patches, "
          f"{skipped['repo']} clone/checkout failures")
    print(f"  wrote {a.out_dir}/cases.json, symptoms.json, "
          f"intent_prompts.jsonl, report.json")
    print(f"\n  NEXT: run intent_prompts.jsonl through the fast tier and save "
          f"the replies as\n  intents.json ([{{id, possible_names, "
          f"name_confidence, flow_pseudo_code}}]), then:")
    print(f"    python features.py --cases {a.out_dir}/cases.json "
          f"--symptoms {a.out_dir}/symptoms.json \\\n"
          f"        --intents {a.out_dir}/intents.json --root-key project "
          f"--root-map <repo->path json> \\\n"
          f"        --root {a.repos} --split-at {split_at} --out swe.npz")
    print(f"    python tune.py swe.npz --group coarse")
    return 0


def _hms(s):
    s = int(s)
    return f"{s // 60}m{s % 60:02d}s" if s >= 60 else f"{s}s"


if __name__ == "__main__":
    sys.exit(main())
