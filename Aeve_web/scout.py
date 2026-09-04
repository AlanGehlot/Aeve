"""SCOUT -- a model reads the repository's NAMES before retrieval runs.

WHY BEFORE. The pipeline already asks a model which files matter, twice: the
fold and the tree. Both are good at it -- 13 of 14 on the tuned set. Both run
AFTER `candidate_functions`, so they can only reorder what survived, and the
thing that decides what survives is `prefer`, produced offline at an average of
1.3 files per case.

Measured on the three held-out losses, with the answer's filename supplied:

    case 23  colors.py         rank 901 (absent) -> 269      peak 3585 -> 102
    case 45  blockmatrix.py    rank 412          -> 123      peak  461 ->  14

Roughly two thousand ranks. Nothing else measured -- name boosts, idf weights,
peak caps, wider windows -- is within an order of magnitude of that. So the
strong chooser is moved to where the weak one was.

WHAT IT SEES: folder paths and file names. Not one line of source, not the
patch, not the answer. The listing comes from `git ls-tree` at the case's
commit, so it needs no checkout and cannot disturb a working tree another case
is using.

WHAT IT RETURNS: `dirs` (the gate) and `prefer` (a soft multiplier). Being
wrong is cheap -- a wrong `prefer` cost about 110 ranks in the same
measurement -- and being right is worth two thousand, so it is asked for ten
files rather than two. An asymmetric bet should be sized like one.
"""
import json, os, subprocess, sys, collections

HERE = os.path.dirname(os.path.abspath(__file__))

#: THE CASE LIST IS A BENCHMARK FIXTURE, NOT A DEPENDENCY OF THE PIPELINE.
#:
#: This used to be `CASES = json.load(open(HERE/"cases50.json"))` at module
#: scope, in four files. Importing any of them on a machine without that
#: fixture raised, and every lookup went through `CASES[id]`, so a repository
#: absent from the fixture could not be run through the pipeline AT ALL.
#: Measured cost: pointed at a real 33k-file checkout the scout could not be
#: invoked, and its two prompts had to be rebuilt by hand outside it.
#:
#: The env var names the file and it is read on FIRST USE, so a run driven by
#: (repo, report) -- which is what production is -- never touches it and never
#: needs it to exist.
_CASES_CACHE = None


def _cases():
    """id -> case dict, or {} when no benchmark fixture is configured."""
    global _CASES_CACHE
    if _CASES_CACHE is None:
        p = os.environ.get("AEVE_CASES") or os.path.join(HERE, "cases50.json")
        try:
            with open(p, encoding="utf-8") as fh:
                _CASES_CACHE = {c["id"]: c for c in json.load(fh)}
        except (OSError, ValueError):
            _CASES_CACHE = {}
    return _CASES_CACHE


def repo_of(case=None):
    """Where the corpus lives. AEVE_REPO wins; the old name still honoured."""
    r = os.environ.get("AEVE_REPO") or os.environ.get("L2D_REPO")
    if r:
        return r
    if case and case.get("project"):
        return os.path.join(HERE, "repos", case["project"].replace("/", "_"))
    return os.path.join(HERE, "repo")

EXT = (".py", ".pyx", ".pyi")
CAP_FILES = int(os.environ.get("SCOUT_CAP", "1400"))


def listing(repo, sha):
    paths = _paths(repo, sha)
    by = collections.defaultdict(list)
    for p in paths:
        by[os.path.dirname(p) or "."].append(os.path.basename(p)[:-3]
                                             if p.endswith(".py") else os.path.basename(p))
    #: BIGGEST FOLDERS FIRST is the wrong order -- it buries a two-file package
    #: that is the whole subject. Alphabetical keeps the tree readable and
    #: keeps sibling packages together, which is how a reader navigates one.
    out, n = [], 0
    for d in sorted(by):
        fs = sorted(by[d])
        n += len(fs)
        if n > CAP_FILES:
            out.append(f"{d}/   ({len(fs)} more files)")
            continue
        out.append(f"{d}/   " + ", ".join(fs))
    return "\n".join(out), len(paths)


def _paths(repo, sha):
    """Source paths at `sha`, or on disk when there is no commit to ask.

    THE SAME SELECTOR THE CORPUS USES. If the scout is shown a file the corpus
    will not contain -- or not shown one it will -- the gate it produces is a
    gate over a different repository than the one being searched.
    """
    import sys
    #: THE ENGINE IS WHEREVER THIS HARNESS SAYS IT IS.
    #:
    #: This used to put a hardcoded container path at the FRONT of `sys.path`,
    #: so on any machine where that directory happened to exist the scout
    #: imported a stale `filesel` -- and silently built its folder tree from a
    #: different file set than the corpus. Measured on a Rust/TypeScript/Svelte
    #: project: 144 files in the tree, 228 in the index, and every `.svelte`
    #: component invisible to the stage that decides where to look.
    for _d in (os.environ.get("AEVE_ENGINE"),
               os.path.join(HERE, "eng"),
               os.path.join(os.path.dirname(HERE), "thinking"),
               "/home/claude/work/thinking"):
        if _d and os.path.isdir(_d):
            while _d in sys.path:
                sys.path.remove(_d)
            sys.path.insert(0, _d)
            break
    import filesel
    if sha:
        r = subprocess.run(f"git ls-tree -r --name-only {sha}", cwd=repo,
                           shell=True, capture_output=True, text=True, timeout=600)
        sel = filesel.Selector(repo)
        return [p for p in r.stdout.splitlines()
                if sel.keep(os.path.join(repo, p))]
    return [os.path.relpath(p, repo).replace(os.sep, "/")
            for p in filesel.walk_source(repo)]


def folders(repo, sha):
    """Folder paths and how many source files each holds. Nothing else."""
    n = collections.Counter(os.path.dirname(p) or "."
                            for p in _paths(repo, sha))
    #: NESTED, NOT FLAT. `django/contrib/admin/templatetags   12` repeats a
    #: prefix that the line above already established; over 250 folders that
    #: is most of the listing. Indentation says the same thing once.
    out, prev = [], []
    for d in sorted(n):
        parts = [] if d == "." else d.split("/")
        i = 0
        while i < len(parts) and i < len(prev) and parts[i] == prev[i]:
            i += 1
        for j in range(i, len(parts)):
            leaf = j == len(parts) - 1
            out.append("  " * j + parts[j] + "/" + (f"   {n[d]}" if leaf else ""))
        if not parts:
            out.append(f"./   {n[d]}")
        prev = parts
    return "\n".join(out), sum(n.values())


#: THE DRILL-DOWN IS A COST-SAVING MEASURE, SO IT SHOULD ONLY RUN WHEN IT SAVES.
#:
#: Splitting the listing into folders-then-files exists because naming every
#: file cost 8.7k tokens a case on a large repository. On a small one it costs
#: MORE than the thing it replaces and it loses cases:
#:
#:     127 source files
#:       step 1 folder tree            57 tok   call 1
#:       step 2 files in those dirs   424 tok   call 2
#:       FULL listing, one shot       552 tok   ONE call
#:
#: and measured on 20 planted bugs, step 1 kept the repository root in 20 cases
#: out of 20 while step 2 -- which sees only the files inside the folders step 1
#: picked -- dropped it in 6. Every target in that corpus is a root-level file,
#: so those 6 survive only because `apply` unions the two answers. That union is
#: a net under a chooser that is wrong a third of the time, not a fix.
#:
#: SO IT WAS MEASURED, AND THE COLLAPSE IS WRONG. One call on the full listing:
#:
#:     gate holds the target   one-shot 14/20   step 2 alone 14/20   UNION 20/20
#:     first guess right        4/20            7/20
#:     target named at all      9/20           11/20
#:
#: A single view drops the root in 6 cases exactly as step 2 does, so the
#: drill-down was never what caused it: a model shown a listing declines to gate
#: to root about a third of the time, whatever shape the listing has. What fixes
#: it is having TWO INDEPENDENT ANSWERS to union -- two chances, not a better
#: prompt. Adding "the directory of every file the model named" to the gate does
#: not help either (14/20), because in those cases it named the wrong files too.
#:
#: The one-shot is also WORSE at naming files (4/20 against 7/20 first guess):
#: step 2's narrowed listing has fewer distractors than the whole repository.
#:
#: So the threshold defaults to 0 -- never collapse -- and this stays as the
#: measurement that says why. The real lesson is the one this project keeps
#: relearning: A GATE IS FATAL, A BONUS IS NOT. `dirs` excludes, so it needs two
#: independent readings before it is allowed to.
ONE_SHOT_TOKENS = int(os.environ.get("SCOUT_ONE_SHOT_TOKENS", "0"))


def one_shot(repo, sha):
    """Is the whole file listing small enough to skip the drill-down?"""
    text, _n = listing(repo, sha)
    return (len(text) / 3.4) <= ONE_SHOT_TOKENS, len(text) / 3.4


def build_folders(ids, path):
    """STEP ONE: FOLDERS ONLY.

    Listing every file cost 8.7k tokens a case -- most of a repository's names
    spent so the model could ignore them. A package tree is two orders of
    magnitude smaller than its file list and carries the same first decision,
    so the drill-down asks for folders first and only expands what it picks.
    """
    cases = _cases()
    head = [
        "A user filed a bug report. Say where to look.",
        "",
        "You get the repository's folder tree ONCE -- every folder, SUBFOLDERS",
        "NESTED under their parent, with a count of the source files each holds",
        "-- then the file names sitting in the ROOT folder, and then all the",
        "bug reports. The tree is the same for every report; answer each one",
        "against it.",
        "",
        "Return two things per case:",
        "  dirs    2-6 folders, most likely first. You will be shown the files",
        "          inside them next, so it costs little to include one you are",
        "          unsure about and a great deal to leave out the right one.",
        "          Include \".\" when the bug could be in a root-level file.",
        "  files   root-level files from the list below that could hold it,",
        "          best first, up to 5. Leave empty if none fit.",
        "",
        #: WHY ROOT FILE NAMES ARE HERE AND NO OTHERS.
        #:
        #: A root-level script belongs to no folder that can be drilled into,
        #: so the folder tree says nothing about it beyond a count -- while
        #: every other file gets named in step 2. Measured on 20 planted bugs,
        #: step 2 dropped "." from the gate in 6 cases and every target was a
        #: root-level file. This is the one place the two-step view is blind.
        'Reply with ONLY JSON:',
        '{"0": {"dirs": ["pkg/sub", "."], "files": ["thing.py", ...]}, ...}',
        "",
    ]
    #: ONE TREE, EVERY REPORT.
    #:
    #: This printed the repository's folder tree once PER CASE. The tree does
    #: not depend on the report -- it is the same bytes twenty times over --
    #: so twenty reports cost 39,546 tokens where the tree is 1,977 of them.
    #: Cases from different repositories still get their own tree; identical
    #: trees are printed once and the reports listed under them.
    blocks = []
    bytree = collections.OrderedDict()
    for i in ids:
        c = cases[i]
        repo = repo_of(c)
        tree, n = folders(repo, c["base_commit"])
        rootf = sorted(os.path.basename(p) for p in _paths(repo, c["base_commit"])
                       if "/" not in p)
        rf = ("\nROOT FILES:  " + ", ".join(rootf)) if rootf else ""
        bytree.setdefault((tree, rf, n, c["project"]), []).append(i)
    for (tree, rf, n, proj), got in bytree.items():
        blocks.append(f"{'='*64}\nREPOSITORY: {proj}   ({n} source files)\n"
                      f"{'='*64}\n{tree}\n{rf}\n")
        for i in got:
            blocks.append(f"CASE {i}\nREPORT: {cases[i]['symptom'][:2500]}\n")
    open(path, "w", encoding="utf-8").write("\n".join(head) + "\n".join(blocks))
    return os.path.getsize(path)


def build_files(ids, picked_path, path):
    """STEP TWO: only the files inside the folders step one chose."""
    cases = _cases()
    picked = json.load(open(picked_path))
    head = [
        "You chose folders for each bug report. Now name the files.",
        "",
        "FOLDERS lists every chosen folder ONCE with the files in it. REPORTS",
        "then gives each bug report and the folders that were chosen for it.",
        "Answer each report using its own folders; the rest are context.",
        "",
        "Return two things per case:",
        "  dirs    the folders most likely to hold it (1-6, from the headers",
        "          below), best first. These RE-WEIGHT the search and never",
        "          exclude: every file in the project is read either way, so a",
        "          folder you are unsure about costs ranks, not the answer.",
        "  files   the files most likely to hold the bug, BEST FIRST, up to 10.",
        "          Only the first two carry real weight, so order matters more",
        "          than length; they re-weight and never exclude.",
        "",
        "Read the report as expected vs observed and ask which component",
        "PRODUCES the thing that went wrong -- not which shares its words.",
        "",
        'Reply with ONLY JSON:',
        '{"0": {"dirs": ["pkg/sub"], "files": ["thing.py", ...]}, ...}',
        "",
    ]
    #: ONE LISTING PER FOLDER, NOT PER CASE.
    #:
    #: Twenty reports chose overlapping folders, so this printed the same file
    #: list again and again -- 178 listings for 98 distinct folders, and
    #: `lib/server/agent-runtime/` (a 50-file listing) sent eight times. The
    #: listing does not depend on the report; only the CHOICE of folders does.
    #: So every chosen folder is listed once, and each case names the folders
    #: it was given. Nothing a case could see before is hidden from it now.
    want_of, listing = {}, collections.OrderedDict()
    for i in ids:
        c = cases[i]
        repo = repo_of(c)
        #: STEP ONE NOW REPLIES {dirs, files}; older runs replied a bare list.
        _p = picked.get(str(i))
        want = [str(d).strip("/ ") for d in
                (_p if isinstance(_p, list) else ((_p or {}).get("dirs") or []))]
        by = collections.defaultdict(list)
        for p in _paths(repo, c["base_commit"]):
            d = os.path.dirname(p) or "."
            if any(d == w or d.startswith(w + "/") for w in want):
                by[d].append(os.path.basename(p))
        want_of[i] = sorted(by)
        for d in sorted(by):
            listing.setdefault(d, sorted(by[d]))
    blocks = [f"{'='*64}\nFOLDERS\n{'='*64}"]
    for d, fs in listing.items():
        blocks.append(f"{d}/   " + ", ".join(fs))
    blocks.append(f"\n{'='*64}\nREPORTS\n{'='*64}")
    for i in ids:
        blocks.append(f"\nCASE {i}\nREPORT: {cases[i]['symptom'][:2500]}\n"
                      f"YOUR FOLDERS: " + ", ".join(want_of[i]))
    open(path, "w", encoding="utf-8").write("\n".join(head) + "\n".join(blocks))
    return os.path.getsize(path)


def build(ids, path):
    cases = _cases()
    head = [
        "A user filed a bug report against a repository. Say WHERE to look,",
        "before any code is read.",
        "",
        "For each case you get the report and the repository's FILE NAMES,",
        "grouped by folder. No source, no contents -- names only.",
        "",
        "Return two things per case:",
        "  dirs    the folders the bug is in, most likely first (1-4). These",
        "          GATE the search: nothing outside them will be read at all,",
        "          so prefer a parent folder when you are unsure.",
        "  files   the files most likely to contain it, best first (up to 10).",
        "          These only re-weight, they do not exclude, so a wrong guess",
        "          is cheap and a missing right answer is not. Name ten unless",
        "          you genuinely cannot think of ten plausible ones.",
        "",
        "Read the report as expected vs observed and ask which component",
        "PRODUCES the thing that went wrong -- not which one shares its words.",
        "A traceback names files outright; use it.",
        "",
        'Reply with ONLY JSON:',
        '{"0": {"dirs": ["pkg/sub"], "files": ["thing.py", ...]}, ...}',
        "Folders as paths from the repository root; files as bare names.",
        "",
    ]
    blocks = []
    for i in ids:
        c = cases[i]
        repo = repo_of(c)
        tree, n = listing(repo, c["base_commit"])
        blocks.append(f"{'='*64}\nCASE {i}   ({c['project']}, {n} source files)\n"
                      f"REPORT: {c['symptom'][:2500]}\n\n{tree}\n")
    open(path, "w", encoding="utf-8").write("\n".join(head) + "\n".join(blocks))
    return os.path.getsize(path)


def apply(ids, reply_path, coarse_path=None):
    """Write the scout's answer where the rig reads its gate.

    STEP TWO MAY WIDEN, NEVER NARROW.

    `dirs` is a gate: nothing outside it is read by any later stage. Step one
    sees the whole package tree and answers generously, as it is told to; step
    two sees only the files inside those folders and was free to re-answer
    `dirs` from that narrower view. Measured on 20 planted bugs, step one kept
    the repository root in 20 cases out of 20 and step two dropped it in 7 --
    and every one of those 7 targets was a root-level file. Seven of seven
    remaining retrieval failures came from this and nothing else.

    A stage that can only see a subset must not be allowed to overrule the
    stage that saw everything. So the gate is the UNION.
    """
    cases = _cases()
    rep = json.load(open(reply_path))
    if isinstance(rep, str):
        rep = json.loads(rep)
    coarse = {}
    if coarse_path and os.path.isfile(coarse_path):
        coarse = json.load(open(coarse_path))
    #: STEP ONE MAY NOW ALSO NAME ROOT FILES. Older replies are a bare list of
    #: folders; both shapes are read, and neither is allowed to narrow.
    def _c_dirs(v):
        return (v or []) if isinstance(v, list) else ((v or {}).get("dirs") or [])
    def _c_files(v):
        return [] if isinstance(v, list) else ((v or {}).get("files") or [])
    for i in ids:
        e = rep.get(str(i)) or {}
        dirs = [str(d).strip("/ ") for d in (e.get("dirs") or [])]
        for d in _c_dirs(coarse.get(str(i))):
            d = str(d).strip("/ ")
            if d not in dirs:
                dirs.append(d)
        files = [os.path.basename(str(f)) for f in (e.get("files") or [])]
        #: STEP ONE'S ROOT FILES GO IN BEHIND STEP TWO'S, NEVER IN FRONT.
        #: Step two saw file names and step one saw only the root listing, so
        #: step two's ordering is the better-informed one; step one is here to
        #: cover what step two could not see, not to outrank it.
        for f in _c_files(coarse.get(str(i))):
            f = os.path.basename(str(f))
            if f not in files:
                files.append(f)
        files = files[:10]
        cd = f"{HERE}/work/{i:03d}"
        os.makedirs(cd, exist_ok=True)
        c = cases[i]
        json.dump([{"id": 0, "file": c["file"], "qname": c["qname"],
                    "line": c["line"] or -1, "symptom": c["symptom"]}],
                  open(f"{cd}/cases.json", "w"))
        json.dump({"0": {"dirs": dirs, "prefer": files}},
                  open(f"{cd}/dirs.json", "w"))
        print(f"  {i:>3} dirs={dirs}  files={files}")


if __name__ == "__main__":
    ids = json.load(open(sys.argv[2]))
    if sys.argv[1] == "plan":
        #: Which shape this repository gets, decided before any model call.
        cases = _cases()
        c = cases[ids[0]]
        repo = repo_of(c)
        ok, tok = one_shot(repo, c["base_commit"])
        print("one_shot" if ok else "drill_down")
        print(f"  full listing ~{tok:,.0f} tokens, threshold {ONE_SHOT_TOKENS}",
              file=sys.stderr)
    elif sys.argv[1] == "folders":
        n = build_folders(ids, sys.argv[3])
        print(f"  step 1 (folders) {n/1000:.0f} KB ~{n/3.4:,.0f} tokens "
              f"({n/3.4/len(ids):,.0f}/case)")
    elif sys.argv[1] == "files":
        n = build_files(ids, sys.argv[3], sys.argv[4])
        print(f"  step 2 (files)   {n/1000:.0f} KB ~{n/3.4:,.0f} tokens "
              f"({n/3.4/len(ids):,.0f}/case)")
    elif sys.argv[1] == "build":
        n = build(ids, sys.argv[3])
        print(f"  scout prompt {n/1000:.0f} KB ~{n/3.4:,.0f} tokens "
              f"({n/3.4/len(ids):,.0f}/case)")
    else:
        apply(ids, sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else None)
