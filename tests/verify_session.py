"""
Re-run the crossover with BundleSession, across multiple repos, plus a
correctness check that the session mode delivers the SAME information.
"""
import os, sys, glob, statistics, random, re
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tokenizers import Tokenizer
from aider.repomap import RepoMap
from aider.models import Model
from aider.io import InputOutput
from aeve_anchor.symbol_table import SymbolTable
from aeve_anchor.context_bundler import ContextBundler, BundleSession

E = Tokenizer.from_file("/usr/local/lib/python3.11/dist-packages/litellm/"
                        "litellm_core_utils/tokenizers/anthropic_tokenizer.json")
def n(s): return len(E.encode(s or "").ids)

REPOS = [("flask", "bench_repos/flask/src/flask"), ("aeve", "aeve_self")]
KS = [1, 2, 3, 5, 8, 12, 20]
io, model = InputOutput(), Model("gpt-4o")


def blocks_of(payload):
    """Normalised set of content blocks a payload delivers (order-independent)."""
    out = set()
    for chunk in re.split(r"===[^=]+===", payload):
        for blk in chunk.split("\n\n"):
            b = blk.strip()
            if b and not b.startswith(">"):
                out.add(b)
    return out


def run(repo_name, repo_path):
    files = [f for f in sorted(glob.glob(os.path.join(repo_path, "**", "*.py"), recursive=True))
             if os.path.getsize(f) > 2000]
    if not files:
        print(f"[{repo_name}] no files"); return
    rm = RepoMap(map_tokens=1024, root=os.path.abspath(repo_path), main_model=model, io=io)
    res = {k: {"aider": [], "old": [], "new": []} for k in KS}
    info_ok = info_bad = 0
    random.seed(7)

    for path in files:
        src = open(path, encoding="utf-8").read()
        try:
            t = SymbolTable(src, "python")
        except Exception:
            continue
        syms = [u.qualified_name for u in t.markers.values()
                if u.node and "function" in u.node.type]
        if len(syms) < max(KS):
            continue
        others = [os.path.abspath(f) for f in files if f != path]
        rmap = rm.get_repo_map(chat_files=[os.path.abspath(path)], other_files=others) or ""
        aider = n(src) + n(rmap)

        for k in KS:
            picks = random.sample(syms, k)
            b = ContextBundler(src, "python")
            old_payloads = [b.build_context([s]) for s in picks]
            sess = BundleSession()
            b2 = ContextBundler(src, "python", file_key=path, session=sess)
            new_payloads = [b2.build_context([s]) for s in picks]

            old_t = sum(n(p) for p in old_payloads)
            new_t = sum(n(p) for p in new_payloads)
            res[k]["aider"].append(aider); res[k]["old"].append(old_t); res[k]["new"].append(new_t)

            # correctness: union of delivered blocks must match
            u_old, u_new = set(), set()
            for p in old_payloads: u_old |= blocks_of(p)
            for p in new_payloads: u_new |= blocks_of(p)
            missing = u_old - u_new
            missing = {m for m in missing if "unchanged, see earlier" not in m}
            if missing: info_bad += 1
            else: info_ok += 1

    nfiles = len(res[KS[0]]["aider"])
    print(f"\n=== {repo_name} === ({nfiles} files with >= {max(KS)} functions)")
    if not nfiles: return
    print(f"{'edits':>5} {'aider':>8} {'aeve now':>10} {'save':>8} {'aeve+session':>14} {'save':>8}")
    for k in KS:
        a = statistics.median(res[k]["aider"]); o = statistics.median(res[k]["old"]); w = statistics.median(res[k]["new"])
        print(f"{k:>5} {a:>8.0f} {o:>10.0f} {100*(1-o/a):>7.1f}% {w:>14.0f} {100*(1-w/a):>7.1f}%")
    print(f"information-preserved check: {info_ok} pass / {info_bad} fail")


for name, path in REPOS:
    run(name, path)
