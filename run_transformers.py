import os
import sys
import time
import subprocess
import hashlib
import asyncio

# Setup paths
repo_url = "https://github.com/huggingface/transformers.git"
repo_dir = os.path.abspath(os.path.join("bench_repos", "transformers"))
log_file = os.path.abspath(os.path.join("tests", "aeve_read", "_6_transformers_vibecoding.log"))

if not os.path.exists("bench_repos"):
    os.makedirs("bench_repos")

if not os.path.exists(repo_dir):
    print("Cloning HuggingFace Transformers (massive library)...")
    subprocess.run(["git", "clone", "--depth", "1", repo_url, repo_dir], check=True)

print("Bootstrapping Aeve environment...")
sys.path.insert(0, os.path.abspath("."))
import bootstrap
bootstrap.ensure_dependencies()

from config import DEFAULT_CONFIG
DEFAULT_CONFIG.code_embedder = "sentence-transformers/all-MiniLM-L6-v2"

# ISOLATE WORKSPACE
os.chdir(repo_dir)
from thinking.executor import _WORKSPACE_VAR, _execute_find_symbol
_WORKSPACE_VAR.set((repo_dir, "transformers"))

from aeve_graph.index import build
key = hashlib.sha256(repo_dir.encode()).hexdigest()[:12]
db_path = str(bootstrap.get_app_dir() / f"graph_{key}.db")

print(f"Building graph to {db_path}...")
t0 = time.time()
build(repo_dir, db_path, force_full=False)
t1 = time.time()
print(f"Graph build took: {t1 - t0:.2f}s")

# Real "Vibecoder" Natural Language Queries
queries = [
    "how to cache key values for rotary positional embeddings in llama",
    "generate text using beam search decoding algorithm",
    "load model weights safetensors shard",
    "quantize linear layer to 8 bit int",
    "fused adam optimizer step update"
]

async def run_tests():
    with open(log_file, "w", encoding="utf-8") as f:
        f.write("=== AEVE REAL VIBECODER BENCHMARK (TRANSFORMERS) ===\n")
        f.write(f"Graph Build Time: {t1 - t0:.2f}s\n\n")
        
        for q in queries:
            print(f"Testing: '{q}'")
            f.write(f"--- VIBECODER QUERY: '{q}' ---\n")
            
            t4 = time.time()
            results = await _execute_find_symbol({"query": q, "limit": 5})
            t5 = time.time()
            
            f.write(f"Search Time: {t5 - t4:.3f}s\n")
            f.write(f"Results:\n{results}\n\n")
            print(f"  -> Done in {t5 - t4:.3f}s")

asyncio.run(run_tests())
print(f"All done! Results saved to {log_file}")
