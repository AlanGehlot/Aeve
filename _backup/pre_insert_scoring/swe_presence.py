"""swe_presence -- does the token web's candidate pool contain the real fix?

THE ONLY QUESTION, AND WHY IT NEEDS NO MODEL

Every number in this project so far traces back to `plant_bugs`, which mutates
ONE EXISTING LINE and then writes a symptom about it. That generator cannot
produce the case its own design would fail on, so 20/20 and 48/48 say nothing
about real bugs. SWE-bench Lite is 300 real issues with the maintainers' real
patches, and the foundational property can be checked against them directly:

    for each instance, does the candidate pool contain a line the gold patch
    touches?

That is `PRESENT ANYWHERE`. No LLM, no API cost, no ranking. If it holds, the
remaining work is ranking and multi-hunk. If it does not, the line-presence
foundation does not survive contact with real bugs and everything built on top
of it is built on sand.

THE THREE OUTCOMES, WHICH MUST NOT BE CONFLATED

  PRESENT     a line the patch deletes or replaces is in the pool.
  MISSED      such a line exists and the pool does not contain it. This is the
              retrieval failing, and `scope_files` tells us whether the scope
              collapsed (the whole repo) or simply missed.
  NO-TARGET   the patch only ADDS lines. There is no buggy line to be present,
              because the bug is code that was never written -- a missing None
              check, an unhandled branch. The web retrieves lines that exist,
              so this class is structurally invisible to it, and no amount of
              tuning changes that. `plant_bugs` cannot generate one, which is
              exactly why this bucket has never been measured.

Reported separately. A run that is "60% present" means something completely
different depending on whether the other 40% is MISSED or NO-TARGET.

    python swe_presence.py --repos D:\\swe_repos --limit 25
    python swe_presence.py --repos D:\\swe_repos --out logs/swe.json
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

HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _hms(sec):
    sec = int(max(0, sec))
    return f"{sec // 3600}h{(sec % 3600) // 60:02d}m" if sec >= 3600 else (
        f"{sec // 60}m{sec % 60:02d}s" if sec >= 60 else f"{sec}s")


class stage:
    """Print BEFORE the slow thing, not after.

    Every long step here is silent by nature -- a full clone of django, a
    corpus build, an NLTK load -- and a run with no output for four minutes is
    indistinguishable from a hung one. This prints the label immediately, then
    the elapsed time when it finishes, so there is never a gap longer than one
    step. No carriage returns: the output is teed to a log, and a redrawn line
    becomes one 40,000-character mess in the file.
    """

    def __init__(self, label, indent=6):
        self.label, self.pad = label, " " * indent

    def __enter__(self):
        self.t0 = time.perf_counter()
        print(f"{self.pad}. {self.label} ...", flush=True)
        return self

    def __exit__(self, *exc):
        dt = time.perf_counter() - self.t0
        mark = "!" if exc[0] else "."
        print(f"{self.pad}{mark} {self.label}: {dt:.1f}s", flush=True)
        return False


# --------------------------------------------------------------------------- #
def patch_targets(patch: str):
    """-> ({file: {line numbers in the ORIGINAL file}}, {file: n_insert_hunks})

    Only `-` and context-adjacent `-` lines count. A `+` line has no position in
    the file being searched -- it does not exist yet -- so a hunk with no `-`
    lines contributes a target of NOTHING, and that is the NO-TARGET class.

    Line numbers are the pre-image (`-`) side, because that is the file the web
    was built from.
    """
    targets, inserts = {}, {}
    cur, old, dels, in_hunk = None, 0, 0, False

    def flush():
        # Count the hunk we are LEAVING, against the file it belonged to. The
        # first version counted on entering a hunk instead, which invented a
        # count before the first hunk and attributed every hunk to the next
        # file -- numbers that looked plausible and were nonsense.
        if in_hunk and cur is not None and dels == 0:
            inserts[cur] = inserts.get(cur, 0) + 1

    for ln in patch.splitlines():
        if ln.startswith("--- "):
            continue
        if ln.startswith("+++ "):
            flush()
            in_hunk, dels = False, 0
            p2 = ln[4:].strip()
            cur = p2[2:] if p2.startswith("b/") else p2
            targets.setdefault(cur, set())
            inserts.setdefault(cur, 0)
            continue
        m = HUNK.match(ln)
        if m:
            flush()
            in_hunk, dels = True, 0
            old = int(m.group(1))
            continue
        if cur is None or not in_hunk:
            continue
        if ln.startswith("-"):
            targets[cur].add(old)
            dels += 1
            old += 1
        elif ln.startswith("+"):
            pass
        else:
            old += 1
    flush()
    return targets, inserts


# --------------------------------------------------------------------------- #
def ensure_repo(cache: str, repo: str, commit: str, verbose=True):
    """Clone once per repo, then check out the instance's base commit.

    `git checkout` of a bare SHA needs the object, and a shallow clone will not
    have it -- so this clones full. django and sympy are the expensive ones;
    everything after the first instance of a repo is just a checkout.
    """
    name = repo.replace("/", "__")
    path = os.path.join(cache, name)
    if not os.path.isdir(os.path.join(path, ".git")):
        os.makedirs(cache, exist_ok=True)
        url = f"https://github.com/{repo}.git"
        print(f"      . cloning {repo} -- FULL clone, this is the slow one "
              f"(django/sympy are ~1GB). git's own progress follows:",
              flush=True)
        # NOT --quiet, and NOT capture_output. A full clone of django is
        # minutes of silence otherwise, which reads as a hang. git writes its
        # progress to stderr; let it through.
        t0 = time.perf_counter()
        proc = subprocess.Popen(["git", "clone", "--progress", url, path],
                                stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True,
                                bufsize=1, errors="replace")
        last = ""
        for line in proc.stdout:
            line = line.rstrip()
            # git redraws percentages with \r; keep only whole steps so the
            # log does not fill with 400 copies of "Receiving objects".
            head = line.split(":")[0]
            if head != last and line:
                print(f"        git: {line[:100]}", flush=True)
                last = head
        proc.wait()
        if proc.returncode:
            return None, f"clone failed (git exit {proc.returncode})"
        print(f"      . cloned {repo} in {_hms(time.perf_counter() - t0)}",
              flush=True)
    r = subprocess.run(["git", "-C", path, "checkout", "--quiet", "--force",
                        commit], capture_output=True, text=True)
    if r.returncode:
        # A commit missing after a successful clone means the branch was
        # force-pushed or the fork is gone; fetch it explicitly before giving up.
        subprocess.run(["git", "-C", path, "fetch", "--quiet", "origin", commit],
                       capture_output=True, text=True)
        r = subprocess.run(["git", "-C", path, "checkout", "--quiet", "--force",
                            commit], capture_output=True, text=True)
        if r.returncode:
            return None, f"checkout {commit[:10]} failed"
    return path, None


# --------------------------------------------------------------------------- #
def check(inst, root, hop=0.5, exe=None, verbose=True, expand=True,
          no_scope=False, adaptive=0):
    import c2e_web as W
    import code2english as c2e

    patch = inst.get("patch") or ""
    targets, inserts = patch_targets(patch)
    targets = {f: v for f, v in targets.items() if f.endswith(".py")}
    n_del = sum(len(v) for v in targets.values())
    n_ins = sum(v for f, v in inserts.items() if f.endswith(".py"))
    if n_del == 0:
        return {"verdict": "NO-TARGET", "files": sorted(targets),
                "insert_hunks": n_ins, "deleted_lines": 0}

    t0 = time.perf_counter()
    if exe and os.path.isfile(exe):
        import c2e_rustload as RL
        with stage("corpus build (rust)"):
            web = RL.to_web(exe, root)
    else:
        with stage("walking .py files"):
            files = c2e.walk_python(root, skip_tests=True)
        with stage(f"corpus build (python, {len(files):,} files)"):
            web = W.Web().build(files, cooc=False, token_scope=False,
                                verbose=False)
    t_build = time.perf_counter() - t0

    sym = inst.get("problem_statement") or ""
    t0 = time.perf_counter()
    with stage(f"english_words ({len(sym):,} chars of issue text)"):
        words = W.english_words(sym)
    # THE SAME EXPANSION THE AGENT LANE RUNS.
    #
    # `web_locator.candidate_functions` widens the symptom's words with
    # `thinking/synonyms.expand` -- thesaurus + WordNet, filtered by
    # `repo_vocab` so only fragments this repo actually uses survive. Measuring
    # presence WITHOUT it measures a pipeline nobody runs.
    #
    # Scope is still computed from the RAW words. A synonym that happens to
    # match a directory name would drag in an unrelated component, and scope is
    # the stage these results say is already the problem.
    added = []
    if expand:
        with stage("synonyms.expand (thesaurus + WordNet, repo-filtered)"):
            try:
                from thinking import synonyms
                # ASK FOR EVERYTHING, THEN CHOOSE BY RARITY.
                #
                # `synonyms.expand` truncates with `sorted(out)[:max_terms]` --
                # ALPHABETICALLY. Every SWE-bench case reported exactly "32
                # from expansion", i.e. it hit the cap every time, so the terms
                # actually used were whichever synonyms happened to start with
                # a, b, c. That is not a selection, it is an accident.
                #
                # A rare term in this repo picks out few lines and is worth
                # landing on; a term on 40,000 lines picks out nothing. So take
                # the whole expansion and keep the rarest by document
                # frequency, which is the same signal the ranker already uses.
                more = synonyms.expand(words, repo_vocab=set(web.vocab),
                                       max_terms=10 ** 6)
                df = web.df
                added = sorted(more, key=lambda t: (df.get(t, 0), t))[:32]
                words = list(dict.fromkeys(list(words) + added))
            except Exception as ex:                           # noqa: BLE001
                print(f"        (unavailable: {ex})", flush=True)
    with stage(f"scope_of ({len(words)} words, {len(added)} from expansion)"):
        only, named = web.scope_of(W.english_words(sym), symptom=sym)
    # ADAPTIVE SCOPE.
    #
    # `scope_of` is a GATE, and the first 23 SWE-bench instances say it is the
    # one losing the answers: 11 of 13 misses had a scope of 1-18 files out of
    # thousands. It was designed for "my mqtt returns one row too many", where
    # the component name is the only path-ish word in the sentence; a GitHub
    # issue is a thousand characters of prose and traceback, so dozens of words
    # match some path segment and the earliest-name rule picks among them
    # almost arbitrarily.
    #
    # The asymmetry is the whole argument for widening: a scope that is too
    # WIDE costs rank, which later stages can fix, while a scope that is too
    # NARROW costs presence, which nothing downstream can recover. So when the
    # scope commits to almost nothing, distrust it and search the repo.
    adaptive_note = ""
    if adaptive and only and len(only) <= adaptive:
        adaptive_note = f" (scope was {len(only)} file(s); widened)"
        only, named = set(), []
    if no_scope:
        # SCOPE OFF. Worth measuring because scope is the prime suspect: 11 of
        # the first 13 misses had a scope of 1-18 files out of thousands, which
        # is `scope_of` committing to one wrong file rather than retrieval
        # failing. If presence jumps with the whole repo in play, scope is the
        # entire problem and the seam is fine.
        only, named = set(), []
    with stage(f"land_english (scope {len(only) if only else len(web.files):,}"
               f" files; first call also loads WordNet, ~4s once)"):
        landed = web.land_english(words, only=only or None, hop=hop)
    with stage(f"compose ({len(landed):,} landed tokens)"):
        full = web.compose(landed, only=only or None, n=10 ** 7, run=8,
                           min_hit=1)
    t_query = time.perf_counter() - t0

    # (relpath, 0-based line) of everything the pool offers.
    pool = set()
    for _s, _w, _o, _y, fi, li, _h in full:
        rel = os.path.relpath(web.files[fi], root).replace(os.sep, "/")
        pool.add((rel, li))

    hit, want = None, 0
    for f, lns in targets.items():
        for one in lns:
            want += 1
            if (f, one - 1) in pool:
                hit = (f, one)
                break
        if hit:
            break

    # FUNCTION-LEVEL PRESENCE. The agent shortlists FUNCTIONS, not lines: if
    # the target line is absent but its enclosing function is in the pool, the
    # model still reads that function and finds the bug. Line presence alone
    # under-reports what the architecture can do, so both are recorded.
    with stage("enclosing functions of the pool"):
        byfile = {}
        for fi in range(len(web.files)):
            rel = os.path.relpath(web.files[fi], root).replace(os.sep, "/")
            byfile.setdefault(rel, fi)
        pool_fns = set()
        for _s2, _w2, _o2, _y2, fi, li, _h2 in full:
            fn = web.func_of(fi).get(li, "")
            if fn:
                rel = os.path.relpath(web.files[fi], root).replace(os.sep, "/")
                pool_fns.add((rel, fn))
        fn_hit = None
        for f, lns in targets.items():
            fi = byfile.get(f)
            if fi is None:
                continue
            m = web.func_of(fi)
            for one in lns:
                fn = m.get(one - 1, "")
                if fn and (f, fn) in pool_fns:
                    fn_hit = f"{f}::{fn}"
                    break
            if fn_hit:
                break

    # WAS THE TARGET'S FILE EVEN IN SCOPE?
    #
    # The decisive split, and it cannot be inferred from the pool size: a small
    # pool means scope was narrow, not that it was WRONG. This says outright
    # whether scope excluded the answer, or kept it and the seam still missed.
    tgt_files = {f for f in targets}
    in_scope = None
    if only:
        scoped_rel = {os.path.relpath(web.files[fi], root).replace(os.sep, "/")
                      for fi in only}
        in_scope = bool(tgt_files & scoped_rel)
    else:
        in_scope = True                       # no scope means every file is in

    n_files = len(web.files)
    scoped = len(only) if only else n_files
    return {
        "verdict": "PRESENT" if hit else "MISSED",
        # JSON has no tuples and no sets; `at` is (file, line) and
        # `scope_words` comes back as a set from `scope_of`.
        "at": list(hit) if hit else None,
        "function_present": fn_hit,
        "expanded_terms": len(added),
        "targets": want, "files": sorted(targets),
        "insert_hunks": n_ins, "deleted_lines": n_del,
        "pool_lines": len(full), "scope_files": scoped, "repo_files": n_files,
        "scope_words": sorted(named or []),
        "target_file_in_scope": in_scope,
        "scope_widened": bool(adaptive_note),
        "scope_collapsed": bool(not only or scoped > 0.5 * n_files),
        "t_build": round(t_build, 2), "t_query": round(t_query, 2),
    }


# --------------------------------------------------------------------------- #
def _flush(rows, path):
    """Rewrite the results file after every instance. Cheap at 300 rows, and
    it means an interrupted run is still a usable partial result."""
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(rows, fh, indent=1)
        os.replace(tmp, path)
    except Exception:                                         # noqa: BLE001
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default="princeton-nlp/SWE-bench_Lite")
    ap.add_argument("--split", default="test")
    ap.add_argument("--json", default="",
                    help="a local .json/.jsonl of instances, instead of "
                         "downloading (fields: instance_id, repo, "
                         "base_commit, problem_statement, patch)")
    ap.add_argument("--repos", required=True, help="clone cache directory")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--only-repo", default="", dest="only_repo")
    ap.add_argument("--hop", type=float, default=0.5)
    ap.add_argument("--adaptive", type=int, default=0, metavar="N",
                    help="if scope_of resolves to N files or fewer, distrust "
                         "it and search the whole repo. A too-wide scope costs "
                         "RANK; a too-narrow one costs PRESENCE, which nothing "
                         "downstream can recover. Try 20.")
    ap.add_argument("--no-scope", action="store_true", dest="no_scope",
                    help="ignore scope_of entirely and search the whole repo. "
                         "The pools get huge; the point is to find out whether "
                         "scope is what is losing the answer.")
    ap.add_argument("--no-expand", action="store_true", dest="no_expand",
                    help="skip thinking/synonyms.expand, to measure what it "
                         "is worth")
    ap.add_argument("--exe", default="", help="c2e_build binary (much faster)")
    ap.add_argument("--out", default="logs/swe_presence.json")
    a = ap.parse_args()

    if a.json:
        raw = open(a.json, encoding="utf-8").read().strip()
        rows = (json.loads(raw) if raw.startswith("[")
                else [json.loads(l) for l in raw.splitlines() if l.strip()])
    else:
        try:
            from datasets import load_dataset
        except ImportError:
            print("  need `pip install datasets`, or pass --json with a local "
                  "copy of the instances")
            return 2
        print(f"  loading {a.dataset} [{a.split}] from HuggingFace -- "
              f"~70MB on the first run, cached after", flush=True)
        with stage(f"load_dataset {a.dataset}", indent=2):
            rows = list(load_dataset(a.dataset, split=a.split))

    if a.only_repo:
        rows = [r for r in rows if r.get("repo") == a.only_repo]
    if a.limit:
        rows = rows[:a.limit]
    # Group by repo so each clone is paid once and the rest are checkouts.
    rows.sort(key=lambda r: (r.get("repo") or "", r.get("base_commit") or ""))
    print(f"  {len(rows)} instance(s) across "
          f"{len({r.get('repo') for r in rows})} repo(s)\n")

    out = []
    counts = {"PRESENT": 0, "MISSED": 0, "NO-TARGET": 0, "ERROR": 0}
    t_all = time.perf_counter()
    for i, inst in enumerate(rows, 1):
        iid = inst.get("instance_id") or f"row{i}"
        el = time.perf_counter() - t_all
        eta = (el / (i - 1) * (len(rows) - i + 1)) if i > 1 else 0
        print(f"\n[{i}/{len(rows)}] {iid}   {inst['repo']}\n"
              f"      elapsed {_hms(el)}"
              + (f", eta {_hms(eta)}" if i > 1 else "")
              + f"   so far: {counts['PRESENT']} present, "
                f"{counts['MISSED']} missed, {counts['NO-TARGET']} no-target",
              flush=True)
        with stage(f"checkout {inst['base_commit'][:10]}"):
            root, err = ensure_repo(a.repos, inst["repo"], inst["base_commit"])
        if err:
            counts["ERROR"] += 1
            out.append({"instance_id": iid, "verdict": "ERROR", "why": err})
            print(f"      => ERROR   {err}", flush=True)
            _flush(out, a.out)
            continue
        try:
            r = check(inst, root, a.hop, a.exe or None,
                      expand=not a.no_expand, no_scope=a.no_scope,
                      adaptive=a.adaptive)
        except Exception as ex:                               # noqa: BLE001
            counts["ERROR"] += 1
            out.append({"instance_id": iid, "verdict": "ERROR",
                        "why": f"{type(ex).__name__}: {ex}"})
            print(f"      => ERROR   {type(ex).__name__}: {ex}", flush=True)
            _flush(out, a.out)
            continue
        r["instance_id"] = iid
        r["repo"] = inst["repo"]
        out.append(r)
        counts[r["verdict"]] += 1
        extra = ""
        if r["verdict"] != "NO-TARGET":
            extra = (f"pool {r['pool_lines']:>7,}  scope {r['scope_files']:>5}/"
                     f"{r['repo_files']:<5}"
                     + ("  WIDENED" if r.get("scope_widened") else "")
                     + ("" if r.get("target_file_in_scope")
                        else "  TARGET FILE NOT IN SCOPE"))
        else:
            extra = f"{r['insert_hunks']} insert-only hunk(s)"
        if r["verdict"] != "NO-TARGET":
            extra += f"   fn:{'YES' if r.get('function_present') else 'no'}"
        print(f"      => {r['verdict']}   {extra}", flush=True)
        # WRITE EVERY TIME. This run is over an hour; a crash at instance 250
        # with the results only in memory would throw all of it away.
        _flush(out, a.out)

    n = len(rows)
    scored = counts["PRESENT"] + counts["MISSED"]
    print(f"\n{'=' * 70}")
    print(f"  PRESENT    {counts['PRESENT']:4}/{n}"
          + (f"   ({100 * counts['PRESENT'] / scored:.0f}% of the "
             f"{scored} that HAVE a target line)" if scored else ""))
    print(f"  MISSED     {counts['MISSED']:4}/{n}    retrieval failed")
    fnp = sum(1 for r in out if r.get("function_present"))
    print(f"  FUNCTION   {fnp:4}/{n}    the target's ENCLOSING FUNCTION was in "
          f"the pool")
    print(f"             (the agent shortlists functions, so this is the "
          f"number it actually depends on)")
    print(f"  NO-TARGET  {counts['NO-TARGET']:4}/{n}    the patch only ADDS "
          f"lines -- structurally invisible")
    print(f"  ERROR      {counts['ERROR']:4}/{n}")
    miss = [r for r in out if r.get("verdict") == "MISSED"]
    if miss:
        wide = [r for r in miss if r.get("scope_files", 0)
                > 0.5 * max(1, r.get("repo_files", 1))]
        excluded = [r for r in miss if r.get("target_file_in_scope") is False]
        seam = [r for r in miss if r.get("target_file_in_scope") is not False]
        print(f"\n  the {len(miss)} MISSED split in TWO, and they are entirely "
              f"different bugs:")
        print(f"    {len(excluded):4}  the target's FILE was not in scope -- "
              f"scope_of threw the answer away before retrieval ran")
        print(f"    {len(seam):4}  the file WAS in scope and the seam still "
              f"missed the line")
        if excluded:
            print(f"         (rerun with --no-scope to see what presence "
                  f"would be without scope_of at all)")
    print(f"  wall clock {time.perf_counter() - t_all:.0f}s")
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    json.dump(out, open(a.out, "w", encoding="utf-8"), indent=1)
    print(f"  wrote {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
