import sys
import os
import json
import asyncio

sys.path.insert(0, os.path.abspath("."))
import bootstrap
bootstrap.ensure_dependencies()

from thinking.executor import execute_tool, _WORKSPACE_VAR, _execute_find_symbol
from config import DEFAULT_CONFIG
DEFAULT_CONFIG.code_embedder = "sentence-transformers/all-MiniLM-L6-v2"

repo_dir = os.path.abspath(os.path.join("bench_repos", "pandas"))
_WORKSPACE_VAR.set((repo_dir, "pandas"))

async def run():
    tool = sys.argv[1]
    with open("d:/Aeve/tool_args.json", "r", encoding="utf-8") as f:
        args = json.load(f)
    if tool == "find_symbol":
        res = await _execute_find_symbol(args)
    else:
        res = await execute_tool(tool, args)
    if isinstance(res, str):
        print(res)
    else:
        print(json.dumps(res, indent=2))

asyncio.run(run())
