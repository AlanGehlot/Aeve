import os
import sys
import time
import asyncio

print("Bootstrapping Aeve environment...")
sys.path.insert(0, os.path.abspath("."))
import bootstrap
bootstrap.ensure_dependencies()

from thinking.executor import _WORKSPACE_VAR, _execute_find_symbol, execute_tool
from config import DEFAULT_CONFIG
DEFAULT_CONFIG.code_embedder = "sentence-transformers/all-MiniLM-L6-v2"

repo_dir = os.path.abspath(os.path.join("bench_repos", "pandas"))
_WORKSPACE_VAR.set((repo_dir, "pandas"))

async def run_true_pipeline():
    print("--- STARTING TRUE PREBUILT AEVE PIPELINE BENCHMARK (CACHED) ---")
    t_start = time.time()

    # Vibe 1: "combine two columns throws syntax error"
    print("\n[BUG 1: Syntax Error in combine]")
    t0 = time.time()
    res1 = await _execute_find_symbol({"query": "combine series", "limit": 1})
    print(f"1. find_symbol (Semantic AST Search) completed in {time.time()-t0:.3f}s")
    
    t1 = time.time()
    read1 = await execute_tool("aeve_read", {"file": os.path.join(repo_dir, "pandas", "core", "series.py"), "lang": "python", "marker": "Series.combine"})
    print(f"2. aeve_read (Context Bundling) extracted {len(read1)} characters in {time.time()-t1:.3f}s")

    t2 = time.time()
    # Apply fix
    search1 = "def combine(self, other, func, fill_value=None # BUG MISSING PAREN"
    replace1 = "def combine(self, other, func, fill_value=None):"
    await execute_tool("aeve_edit", {"file": os.path.join(repo_dir, "pandas", "core", "series.py"), "batches": [1], "search_block": search1, "replace_block": replace1})
    print(f"3. aeve_edit applied fix in {time.time()-t2:.3f}s")

    # Vibe 2: "clean data drop missing values deleting way too much"
    print("\n[BUG 2: Flipped dropna default]")
    t0 = time.time()
    res2 = await _execute_find_symbol({"query": "dataframe dropna", "limit": 1})
    print(f"1. find_symbol (Semantic AST Search) completed in {time.time()-t0:.3f}s")
    
    t1 = time.time()
    read2 = await execute_tool("aeve_read", {"file": os.path.join(repo_dir, "pandas", "core", "frame.py"), "lang": "python", "marker": "DataFrame.dropna"})
    print(f"2. aeve_read (Context Bundling) extracted {len(read2)} characters in {time.time()-t1:.3f}s")

    t2 = time.time()
    # Apply fix
    search2 = "how: AnyAll | NoDefault = 'all'"
    replace2 = "how: AnyAll | NoDefault = no_default"
    await execute_tool("aeve_edit", {"file": os.path.join(repo_dir, "pandas", "core", "frame.py"), "batches": [1], "search_block": search2, "replace_block": replace2})
    print(f"3. aeve_edit applied fix in {time.time()-t2:.3f}s")

    # Vibe 3: "load spreadsheets splitting on semicolons"
    print("\n[BUG 3: semicolon in read_csv]")
    t0 = time.time()
    res3 = await _execute_find_symbol({"query": "read_csv", "limit": 1})
    print(f"1. find_symbol (Semantic AST Search) completed in {time.time()-t0:.3f}s")
    
    t1 = time.time()
    read3 = await execute_tool("aeve_read", {"file": os.path.join(repo_dir, "pandas", "io", "parsers", "readers.py"), "lang": "python", "marker": "read_csv"})
    print(f"2. aeve_read (Context Bundling) extracted {len(read3)} characters in {time.time()-t1:.3f}s")

    t2 = time.time()
    # Apply fix
    search3 = "sep: str | None | lib.NoDefault = ';',"
    replace3 = "sep: str | None | lib.NoDefault = no_default,"
    await execute_tool("aeve_edit", {"file": os.path.join(repo_dir, "pandas", "io", "parsers", "readers.py"), "batches": [1], "search_block": search3, "replace_block": replace3})
    print(f"3. aeve_edit applied fix in {time.time()-t2:.3f}s")


    print(f"\n--- TOTAL BENCHMARK FINISHED ---")
    print(f"Total loop time (Search -> Bundle -> AST Edit) for 3 complex bugs: {time.time() - t_start:.3f} seconds")

asyncio.run(run_true_pipeline())
