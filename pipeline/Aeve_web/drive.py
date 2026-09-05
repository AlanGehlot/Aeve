"""Check out each SWE case's commit, run phase 1, cache the pool. Resumable."""
import json, os, subprocess, sys, time, collections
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

STAGE = os.environ.get("SWE_STAGE", "b")
OUTD = f"{HERE}/{STAGE}"
os.makedirs(OUTD, exist_ok=True)
os.makedirs(f"{HERE}/work", exist_ok=True)
only = sys.argv[1] if len(sys.argv) > 1 else ""

def sh(cmd, cwd=None, t=900):
    return subprocess.run(cmd, cwd=cwd, shell=True, capture_output=True,
                          text=True, timeout=t)

ONLY=set(json.load(open(os.environ["SWE_ONLY"]))) if os.environ.get("SWE_ONLY") else None
CASES=[c for c in _cases().values() if ONLY is None or c["id"] in ONLY]
CASES.sort(key=lambda c: (c["project"], c["base_commit"]))
for c in CASES:
    i = c["id"]
    if only and only not in c["project"]:
        continue
    dst = f"{OUTD}/{i:03d}.json"
    if os.path.isfile(dst):
        continue
    repo = repo_of(c)
    t0 = time.time()
    for _l in ("index.lock", "shallow.lock"):
        try: os.remove(f"{repo}/.git/{_l}")
        except OSError: pass
    #: A LOCAL CORPUS HAS NO COMMIT TO CHECK OUT. `base_commit` empty means
    #: the tree on disk IS the corpus, so there is nothing to move.
    r = sh("true", cwd=repo) if not c.get("base_commit") else \
        sh(f"git checkout -f {c['base_commit']}", cwd=repo, t=1800)
    if r.returncode:
        json.dump({"ok": False, "err": "checkout: " + r.stderr[-300:]}, open(dst, "w"))
        print(f"  {i:>3} {c['instance_id']:<32} CHECKOUT FAILED", flush=True)
        continue
    cd = f"{HERE}/work/{i:03d}"
    os.makedirs(cd, exist_ok=True)
    json.dump([{"id": 0, "file": c["file"], "qname": c["qname"],
                "line": c["line"] if c["line"] else -1,
                "symptom": c["symptom"]}], open(f"{cd}/cases.json", "w"))
    #: THE SCOUT'S ANSWER WINS WHEN THERE IS ONE. `SWE_KEEP_DIRS` says the
    #: gate in this case folder was written by the scout phase and must not be
    #: overwritten with the offline chooser's.
    if not (os.environ.get("SWE_KEEP_DIRS") and os.path.isfile(f"{cd}/dirs.json")):
        json.dump({"0": {"dirs": c["dirs"], "prefer": c["prefer"]}},
                  open(f"{cd}/dirs.json", "w"))
    env = dict(os.environ,
               RIG_ROOT=repo, RIG_CASES=f"{cd}/cases.json",
               RIG_DIRS=f"{cd}/dirs.json", RIG_LLM=f"{cd}/llm.json",
               SWE_OUT=dst, PYTHONWARNINGS="ignore",
               #: Set-iteration order over strings is randomised per process,
               #: and candidate tie-breaks read it. Pinned so two runs of one
               #: configuration are comparable.
               PYTHONHASHSEED="0")
    p = subprocess.run([sys.executable, f"{HERE}/stage_b.py"], env=env,
                       capture_output=True, text=True, timeout=2400)
    if not os.path.isfile(dst):
        json.dump({"ok": False, "err": (p.stderr or "")[-400:]}, open(dst, "w"))
    d = json.load(open(dst))
    d["secs"] = round(time.time() - t0, 1)
    json.dump(d, open(dst, "w"))
    st = (f"rank {d['rank']:>5}  pool {d['n_pool']:>5}" if d.get("ok")
          else "ERR " + str(d.get("err"))[:70])
    print(f"  {i:>3} {c['instance_id']:<32} {st}   {d['secs']}s", flush=True)
