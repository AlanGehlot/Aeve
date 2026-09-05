"""Per-candidate structural breadcrumbs for pass 2: class, and what it mutates.

Pass 1 gets these inside the graph. Pass 2 was handed a flat run of functions
with no marker of which object they belong to -- fifteen methods of one
god-class, printed as if they were fifteen unrelated functions.
"""
import json, os, subprocess, sys, io, contextlib
HERE = os.path.dirname(os.path.abspath(__file__))

#: THE CASE LIST IS A BENCHMARK FIXTURE, NOT A DEPENDENCY OF THE PIPELINE.
#:
#: This used to be `CASES = json.load(open(HERE/"cases50.json"))` at module
#: scope, in four files. Importing any of them on a machine without that
#: fixture raised, and every lookup went through `_cases()[id]`, so a repository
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

#: WHERE THE ENGINE IS. `AEVE_ENGINE` if set; else the `thinking/` folder
#: beside this harness's parent (D:\Aeve\l2d_harness -> D:\Aeve\thinking);
#: else the container layout. Both the folder and its parent go on the path,
#: because `c2e_web.py` lives at the repository root and the rest in
#: `thinking/`.
def _engine():
    """The folder holding `rig.py`.

    THIS FILE'S OWN DIRECTORY IS TRIED FIRST, and that ordering is the whole
    point. The list used to start at a GUESS -- a sibling `thinking/`, then a
    hardcoded container path -- and `sys.path[:0]` puts the winner AHEAD of
    everything, so a module sitting beside its engine still imported a
    different, older engine from wherever the guess happened to land. Measured
    while moving the engine: `Aeve_web/meta.py` imported `rig.py` from a stale
    tree and died on a fixture that the local copy no longer requires.

    `AEVE_ENGINE` still wins when set, because an explicit override should.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    for cand in (os.environ.get("AEVE_ENGINE"),
                 here,
                 os.path.join(os.path.dirname(here), "thinking"),
                 os.path.join(os.path.dirname(here), "engine"),
                 os.path.join(os.path.dirname(here), "pipeline"),
                 "/home/claude/work/thinking"):
        if cand and os.path.isfile(os.path.join(cand, "rig.py")):
            return cand
    raise SystemExit("set AEVE_ENGINE to the folder holding rig.py")
W = os.path.dirname(_engine())
sys.path[:0] = [_engine(), W]
import cpg, evidence, filesel
STAGE = os.environ.get("SWE_STAGE", "b")
_EV = {}


def _ev(repo):
    if repo not in _EV:
        _EV[repo] = evidence.get(repo, filesel.walk_source(repo, skip_tests=True,
                                                          verbose=False))
    return _EV[repo]

#: An absent stage directory means "nothing extracted yet", not a crash on
#: import. Same rule as the case list: benchmark scaffolding must never be a
#: precondition for loading pipeline code.
_STAGE_DIR = f"{HERE}/{STAGE}"
for f in sorted(os.listdir(_STAGE_DIR) if os.path.isdir(_STAGE_DIR) else []):
    if not f.endswith(".json") or not f[:3].isdigit():
        continue
    i = int(f[:3]); p = f"{HERE}/{STAGE}/{f}"
    d = json.load(open(p))
    if not d.get("ok") or d.get("meta"):
        continue
    c = _cases()[i]
    repo = repo_of(c)
    try: os.remove(f"{repo}/.git/index.lock")
    except OSError: pass
    if c["base_commit"]:
        subprocess.run(f"git checkout -f {c['base_commit']}", cwd=repo,
                       shell=True, capture_output=True, text=True, timeout=900)
    cache, meta = {}, {}
    for k in d["order"]:
        rel, fn = k.split("::", 1)
        if rel not in cache:
            with contextlib.redirect_stdout(io.StringIO()):
                try:
                    _d, _s, _n, m, cl = cpg.decisions(os.path.join(repo, rel))
                except Exception:
                    _d, m, cl = {}, {}, {}
            cache[rel] = (m, cl, _d)
        m, cl, _d = cache[rel]
        #: For a module-level binding the useful summary is its KEYS, the way
        #: a class's is its methods. `decisions` records them as `entry` rows.
        #: THE MAP SHOWS VALUES, NOT ONLY KEYS. A bug in a template string
        #: or a mapping's right-hand side was invisible by construction when
        #: only keys were printed (`'return_stmt': 'return {value}'` ->
        #: `'return'` changed nothing on the map). A short value rides along
        #: with its key; a long one is a body and stays a key.
        rows = [r for r in (_d.get(fn) or []) if r[3] == "entry"]

        def _lab(r):
            k, _, v = str(r[1]).partition(":")
            k = k.strip().strip("'\"")
            v = v.strip()
            return f"{k}={v}" if 0 < len(v) <= 44 else k
        #: UNUSUAL ENTRIES FIRST. `evidence` says which of this table's
        #: values differ from what sibling tables hold under the same key --
        #: that is exactly the entry a reader should see. Then an even
        #: spread across the rest: every grammar dict in this project opens
        #: with the same eight keys, so the head discriminates nothing.
        #: THREE TIERS. (1) entries on lines the search actually landed on
        #: -- `hot`, best first; (2) entries whose value differs from what
        #: sibling tables mostly agree on; (3) an even spread of the rest.
        #: Twelve in all, so a table is a paragraph and not a page.
        ev = _ev(repo)
        hot = (d.get("hot") or {}).get(k) or []
        hot = [x[0] if isinstance(x, (list, tuple)) else x for x in hot]
        h_rank = {ln: n for n, ln in enumerate(hot)}
        dis = {}
        for r in rows:
            dg = ev.entry_disagreement(rel, r[0])
            if dg and dg[0][0] >= 0.34:
                dis[id(r)] = dg[0][0]
        tier1 = sorted((r for r in rows if r[0] in h_rank), key=lambda r: h_rank[r[0]])[:5]
        used = {id(r) for r in tier1}
        tier2 = sorted((r for r in rows if id(r) in dis and id(r) not in used),
                       key=lambda r: -dis[id(r)])[:4]
        used |= {id(r) for r in tier2}
        rest = [r for r in rows if id(r) not in used]
        n = max(0, 12 - len(tier1) - len(tier2))
        if n and len(rest) > n:
            step = len(rest) / float(n)
            rest = [rest[int(j * step)] for j in range(n)]
        elif not n:
            rest = []
        ent = [_lab(r) for r in tier1 + tier2 + rest]
        meta[k] = {"class": cl.get(fn, ""), "mutates": (m.get(fn) or [])[:6],
                   "entries": ent}
    d["meta"] = meta
    json.dump(d, open(p, "w"))
    print(f"  {i:>3} {c['instance_id']:<32} {len(meta)} candidates", flush=True)
print("META_DONE")
