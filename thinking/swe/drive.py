"""Check out each SWE case's commit, run phase 1, cache the pool. Resumable."""
import json, os, subprocess, sys, time, collections
HERE = os.path.dirname(os.path.abspath(__file__))
CASES = json.load(open(f"{HERE}/cases50.json"))
STAGE = os.environ.get("SWE_STAGE", "b")
OUTD = f"{HERE}/{STAGE}"
os.makedirs(OUTD, exist_ok=True)
os.makedirs(f"{HERE}/work", exist_ok=True)
only = sys.argv[1] if len(sys.argv) > 1 else ""

def sh(cmd, cwd=None, t=900):
    return subprocess.run(cmd, cwd=cwd, shell=True, capture_output=True,
                          text=True, timeout=t)

ONLY=set(json.load(open(os.environ["SWE_ONLY"]))) if os.environ.get("SWE_ONLY") else None
CASES=[c for c in CASES if ONLY is None or c["id"] in ONLY]
CASES.sort(key=lambda c: (c["project"], c["base_commit"]))
for c in CASES:
    i = c["id"]
    if only and only not in c["project"]:
        continue
    dst = f"{OUTD}/{i:03d}.json"
    if os.path.isfile(dst):
        continue
    repo = os.environ.get("L2D_REPO") or f"{HERE}/repos/{c['project'].replace('/', '_')}"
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
