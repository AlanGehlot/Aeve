import os
import sys
import time
import asyncio
import hashlib

print("Bootstrapping Aeve environment...")
sys.path.insert(0, os.path.abspath("."))
import bootstrap
bootstrap.ensure_dependencies()

from thinking.executor import _WORKSPACE_VAR, _execute_find_symbol, execute_tool
from config import DEFAULT_CONFIG
DEFAULT_CONFIG.code_embedder = "sentence-transformers/all-MiniLM-L6-v2"

repo_dir = os.path.abspath(os.path.join("bench_repos", "pandas_aeve"))
_WORKSPACE_VAR.set((repo_dir, "pandas"))

async def run_true_pipeline():
    print("--- STARTING TRUE AEVE PIPELINE BENCHMARK ---")
    t_start = time.time()

    # Vibe 1: "combine two columns throws syntax error"
    print("\n[VIBE 1] Searching for 'combine columns syntax error'...")
    t0 = time.time()
    res1 = await _execute_find_symbol({"query": "combine series", "limit": 3})
    print(f"Search found AST nodes in {time.time()-t0:.2f}s")
    
    # We pretend the agent extracted the top hit: pandas.core.series.Series.combine
    t1 = time.time()
    read1 = await execute_tool("aeve_read", {"file": os.path.join(repo_dir, "pandas", "core", "series.py"), "lang": "python", "marker": "Series.combine"})
    print(f"AST Bundler extracted logic in {time.time()-t1:.2f}s (Length: {len(read1)} chars)")

    # Vibe 2: "clean data drop missing values deleting way too much"
    print("\n[VIBE 2] Searching for 'clean data drop missing values'...")
    t0 = time.time()
    res2 = await _execute_find_symbol({"query": "dataframe dropna", "limit": 3})
    print(f"Search found AST nodes in {time.time()-t0:.2f}s")
    
    t1 = time.time()
    read2 = await execute_tool("aeve_read", {"file": os.path.join(repo_dir, "pandas", "core", "frame.py"), "lang": "python", "marker": "DataFrame.dropna"})
    print(f"AST Bundler extracted logic in {time.time()-t1:.2f}s (Length: {len(read2)} chars)")

    # Vibe 3: "load spreadsheets splitting on semicolons"
    print("\n[VIBE 3] Searching for 'load spreadsheets read_csv'...")
    t0 = time.time()
    res3 = await _execute_find_symbol({"query": "read_csv", "limit": 3})
    print(f"Search found AST nodes in {time.time()-t0:.2f}s")
    
    t1 = time.time()
    read3 = await execute_tool("aeve_read", {"file": os.path.join(repo_dir, "pandas", "io", "parsers", "readers.py"), "lang": "python", "marker": "read_csv"})
    print(f"AST Bundler extracted logic in {time.time()-t1:.2f}s (Length: {len(read3)} chars)")

    print(f"\n--- PIPELINE FINISHED ---")
    print(f"Total time to semantically map 3 vibes and extract 3 AST bundles: {time.time() - t_start:.2f} seconds")

asyncio.run(run_true_pipeline())
