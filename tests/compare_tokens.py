"""
Head-to-head context-token comparison: aider vs Aeve. No LLM calls.

For each target symbol in a repo, measures the context an agent would send
in order to edit that symbol:

  aider   = full text of the target file (aider adds edited files to the chat)
            + repo-map of every other file (signatures, PageRank-ranked, budgeted)
  aeve    = ContextBundler output (imports + intra-file dep skeletons + target body)
  fullfile= the target file alone  <- the baseline aeve_read_cli.py currently reports against

Token counts use tiktoken o200k_base, not len//4.
"""
import os, sys, glob, json, statistics
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from tokenizers import Tokenizer
from aider.repomap import RepoMap
from aider.models import Model
from aider.io import InputOutput

from aeve_anchor.symbol_table import SymbolTable
from aeve_anchor.context_bundler import ContextBundler

TOKJSON = "/usr/local/lib/python3.11/dist-packages/litellm/litellm_core_utils/tokenizers/anthropic_tokenizer.json"
ENC = Tokenizer.from_file(TOKJSON)
def ntok(s): return len(ENC.encode(s or "").ids)

REPO = sys.argv[1] if len(sys.argv) > 1 else "bench_repos/flask/src/flask"
MAP_TOKENS = int(os.environ.get("MAP_TOKENS", "1024"))

files = sorted(glob.glob(os.path.join(REPO, "**", "*.py"), recursive=True))
files = [f for f in files if os.path.getsize(f) > 0]
print(f"repo: {REPO}   files: {len(files)}   aider map budget: {MAP_TOKENS}\n")

io = InputOutput()
model = Model("gpt-4o")
rm = RepoMap(map_tokens=MAP_TOKENS, root=os.path.abspath(REPO),
             main_model=model, io=io, verbose=False)

rows = []
for path in files:
    src = open(path, encoding="utf-8").read()
    try:
        table = SymbolTable(src, "python")
    except Exception:
        continue
    # target every function/method with a real body
    targets = [u.qualified_name for u in table.markers.values()
               if u.node and u.node.type in ("function_definition", "decorated_definition")]
    if not targets:
        continue

    abspath = os.path.abspath(path)
    others = [os.path.abspath(f) for f in files if f != path]
    try:
        repo_map = rm.get_repo_map(chat_files=[abspath], other_files=others) or ""
    except Exception as e:
        repo_map = ""
    aider_ctx = ntok(src) + ntok(repo_map)
    fullfile = ntok(src)

    bundler = ContextBundler(src, "python")
    for qn in targets:
        try:
            bundle = bundler.build_context([qn])
        except Exception:
            continue
        if "=== TARGET FUNCTIONS (FULL BODY) ===" not in bundle:
            continue
        body = bundle.split("=== TARGET FUNCTIONS (FULL BODY) ===", 1)[1].strip()
        if not body:          # unresolved target -> empty bundle, not a real datapoint
            continue
        rows.append(dict(file=os.path.relpath(path, REPO), symbol=qn,
                         aeve=ntok(bundle), aider=aider_ctx,
                         aider_map=ntok(repo_map), fullfile=fullfile))

def pct(a, b):  # savings of a vs b
    return 100.0 * (1 - a / b) if b else 0.0

print(f"{len(rows)} target symbols measured\n")
sav_aider = [pct(r["aeve"], r["aider"]) for r in rows]
sav_full  = [pct(r["aeve"], r["fullfile"]) for r in rows]

print("Aeve bundle vs AIDER (full target file + repo map)")
print(f"   median saving : {statistics.median(sav_aider):6.1f}%")
print(f"   mean saving   : {statistics.mean(sav_aider):6.1f}%")
print(f"   worst / best  : {min(sav_aider):6.1f}% / {max(sav_aider):6.1f}%")
print(f"   median tokens : aeve {statistics.median(r['aeve'] for r in rows):.0f}"
      f"  vs aider {statistics.median(r['aider'] for r in rows):.0f}")
print()
print("Aeve bundle vs FULL FILE ONLY  (the baseline aeve_read_cli.py reports)")
print(f"   median saving : {statistics.median(sav_full):6.1f}%")
print(f"   mean saving   : {statistics.mean(sav_full):6.1f}%")
print()
print(f"aider repo-map alone, median: {statistics.median(r['aider_map'] for r in rows):.0f} tokens"
      f"  (cross-file symbols; aeve sends 0 cross-file context)")

json.dump(rows, open("token_rows.json", "w"), indent=1)

# split by target file size, since that's where the two diverge
small = [r for r in rows if r["fullfile"] < 1500]
large = [r for r in rows if r["fullfile"] >= 6000]
for name, grp in (("target file < 1.5k tokens", small), ("target file > 6k tokens", large)):
    if grp:
        s = [pct(r["aeve"], r["aider"]) for r in grp]
        print(f"\n{name}: n={len(grp)}  median saving vs aider {statistics.median(s):.1f}%")
