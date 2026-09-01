"""
Persistent semantic search — shows REAL per-query latency.

The one-shot script reloads the model and re-embeds everything each run, which is NOT how
real-time works. Here the model + vectors stay resident: you pay load+index ONCE (and the
index is cached to disk, so the 2nd run skips it), then every query is just "embed one
string + dot product" — and it prints how many milliseconds that took.

    python semantic_repl.py "C:\\Users\\Shivali Choudhary\\Desktop\\etset"
then type queries. Blank line quits. Delete emb_cache_*.npy to rebuild the index.

Uses SHORT text (signature + docstring) per symbol — faster to embed AND less noisy than
whole bodies (stops giant __init__ blocks from crowding the top).
"""
import sys, os, ast, glob, time, hashlib
import numpy as np
from sentence_transformers import SentenceTransformer

folder = sys.argv[1] if len(sys.argv) > 1 else "."
MODEL = "jinaai/jina-embeddings-v2-base-code"

def symbols(folder):
    out = []
    for path in glob.glob(os.path.join(folder, "**", "*.py"), recursive=True):
        try:
            src = open(path, encoding="utf-8", errors="ignore").read(); tree = ast.parse(src)
        except Exception:
            continue
        for p in ast.walk(tree):
            for c in ast.iter_child_nodes(p): c._parent = p
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                par = getattr(node, "_parent", None)
                cls = par.name if isinstance(par, ast.ClassDef) else ""
                qn = f"{cls}.{node.name}" if cls else node.name
                seg = ast.get_source_segment(src, node) or node.name
                head = seg.split(":")[0][:120]                 # signature line only
                doc = ast.get_docstring(node) or ""
                out.append((qn, f"{qn} {head} {doc[:200]}"))    # SHORT text
    d = {}
    for q, t in out: d.setdefault(q, t)
    return list(d.items())

t0 = time.time()
print("loading model (one-time, stays resident in real use)...")
model = SentenceTransformer(MODEL, trust_remote_code=True)
print(f"  model loaded in {time.time()-t0:.1f}s")

syms = symbols(folder)
qn = [q for q, _ in syms]
key = hashlib.md5((os.path.abspath(folder) + str(len(syms))).encode()).hexdigest()[:8]
cache = f"emb_cache_{key}.npy"

t0 = time.time()
if os.path.exists(cache):
    S = np.load(cache)
    print(f"  loaded {len(syms)} cached vectors from disk in {time.time()-t0:.2f}s  (this is what a warm start costs)")
else:
    print(f"indexing {len(syms)} symbols (ONE-TIME — cached to disk after)...")
    S = model.encode([t for _, t in syms], normalize_embeddings=True, show_progress_bar=True)
    np.save(cache, S)
    print(f"  indexed + cached in {time.time()-t0:.1f}s")

print("\nReady. Type a query; blank line quits. Each query prints its latency:\n")
while True:
    try:
        q = input("query> ").strip()
    except EOFError:
        break
    if not q:
        break
    t = time.time()
    v = model.encode([q], normalize_embeddings=True)[0]
    order = np.argsort(-(S @ v))[:6]
    ms = (time.time() - t) * 1000
    print(f"  [{ms:.0f} ms per query]")
    for i in order:
        print("   ", qn[i])
    print()
