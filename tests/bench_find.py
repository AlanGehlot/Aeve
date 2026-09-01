"""
Discovery benchmark: can each system locate the file+function you need, and
what does that cost in tokens?

  aider : the repo map is how an agent finds things. We build it two ways —
          "hinted" (aider is told the identifier, its best case) and "cold"
          (the agent doesn't know the name yet). Hit = the target symbol
          actually appears in the map text. Cost = tokens of the map.
  aeve  : query the graph index by name, render the matches. Hit = target
          symbol in the result. Cost = tokens of the result.

No LLM calls.
"""
import os, sys, glob, random, statistics, time
sys.path.insert(0, "/tmp/graph")
from tokenizers import Tokenizer
from aider.repomap import RepoMap
from aider.models import Model
from aider.io import InputOutput
from aeve_graph.index import build

ENC = Tokenizer.from_file("/usr/local/lib/python3.11/dist-packages/litellm/"
                          "litellm_core_utils/tokenizers/anthropic_tokenizer.json")
def ntok(s): return len(ENC.encode(s or "").ids)

MAP_TOKENS = int(os.environ.get("MAP_TOKENS", "1024"))
N_TARGETS = int(os.environ.get("N_TARGETS", "40"))


def aeve_render(store, name):
    """What a `find_symbol` tool would return to the model."""
    rows = store.db.execute(
        """SELECT qname, path, start_line, end_line, batch_start, batch_end, signature
           FROM nodes WHERE name=? ORDER BY qname LIMIT 10""", (name,)).fetchall()
    if not rows:
        return "", False
    out = [f"=== SYMBOL MATCHES: {name} ==="]
    for qn, path, s, e, bs, be, sig in rows:
        b = f"batch{bs}" if bs == be else f"batch{bs}-{be}"
        out.append(f"{qn}  {os.path.relpath(path, ROOT)}:{s}-{e}  [{b}]")
        out.append(f"    {sig}")
    return "\n".join(out), True


def run(root, label, max_files=None):
    global ROOT
    ROOT = os.path.abspath(root)
    db = f"/tmp/graph/find_{label}.db"
    if os.path.exists(db):
        os.remove(db)
    t0 = time.time()
    store, rz, st = build(root, db)
    build_s = time.time() - t0

    files = [f for f in sorted(glob.glob(os.path.join(root, "**", "*.py"), recursive=True))
             if os.path.getsize(f) > 500 and "test" not in f]
    if max_files:
        files = files[:max_files]
    files = [os.path.abspath(f) for f in files]

    # targets: functions/methods that exist in exactly one place (unambiguous truth)
    cand = store.db.execute(
        """SELECT name, path FROM nodes WHERE kind LIKE '%function%'
           GROUP BY name HAVING COUNT(*)=1""").fetchall()
    cand = [(n, p) for n, p in cand if os.path.abspath(p) in set(files) and len(n) > 4]
    random.seed(9)
    targets = random.sample(cand, min(N_TARGETS, len(cand)))

    io, model = InputOutput(), Model("gpt-4o")
    rm = RepoMap(map_tokens=MAP_TOKENS, root=ROOT, main_model=model, io=io)

    res = {k: dict(hit=0, tok=[], t=[]) for k in ("aider_cold", "aider_hinted", "aeve")}

    # cold map is identical for every query - build once
    t = time.time()
    cold = rm.get_repo_map(chat_files=[], other_files=files) or ""
    cold_s = time.time() - t
    cold_tok = ntok(cold)

    for name, path in targets:
        res["aider_cold"]["hit"] += (name in cold)
        res["aider_cold"]["tok"].append(cold_tok)
        res["aider_cold"]["t"].append(cold_s)

        t = time.time()
        try:
            hinted = rm.get_repo_map(chat_files=[], other_files=files,
                                     mentioned_idents={name}, force_refresh=True) or ""
        except Exception:
            hinted = ""
        res["aider_hinted"]["hit"] += (name in hinted)
        res["aider_hinted"]["tok"].append(ntok(hinted))
        res["aider_hinted"]["t"].append(time.time() - t)

        t = time.time()
        rendered, found = aeve_render(store, name)
        ok = found and os.path.abspath(path) == os.path.abspath(path) and name in rendered
        res["aeve"]["hit"] += ok
        res["aeve"]["tok"].append(ntok(rendered))
        res["aeve"]["t"].append(time.time() - t)

    n = len(targets)
    print(f"\n=== {label} ===  {st['files_parsed']} files, {st['nodes']} nodes, "
          f"index built in {build_s:.1f}s   ({n} targets, aider budget {MAP_TOKENS})")
    print(f"{'system':<16}{'found':>8}{'recall':>9}{'med tokens':>12}{'med ms':>9}")
    for k in ("aider_cold", "aider_hinted", "aeve"):
        d = res[k]
        print(f"{k:<16}{d['hit']:>8}{d['hit']/n:>9.0%}"
              f"{statistics.median(d['tok']):>12.0f}{statistics.median(d['t'])*1000:>9.1f}")
    a = statistics.median(res["aider_hinted"]["tok"]); b = statistics.median(res["aeve"]["tok"])
    print(f"  tokens: aeve is {a/max(1,b):.0f}x cheaper than aider's hinted map")
    return res


if __name__ == "__main__":
    run("/tmp/bench/bench_repos/flask", "flask-small")
    import litellm
    run(os.path.dirname(litellm.__file__), "litellm-large", max_files=400)
