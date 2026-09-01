import sys
import os
import asyncio
import argparse
sys.path.insert(0, "d:/Aeve")
from thinking.executor import execute_tool
from aeve_flow.cpg_ts import build_graph_safe

async def main():
    if len(sys.argv) < 2:
        print("Usage: python cli.py [find_symbol|read|edit] ...")
        sys.exit(1)
        
    cmd = sys.argv[1]
    
    if cmd == "find_symbol":
        query = sys.argv[2]
        res = await execute_tool("find_symbol", {"query": query})
        print(res)
        
    elif cmd == "read":
        file_path = sys.argv[2]
        lang = sys.argv[3]
        marker = sys.argv[4]
        cmd_str = f"python d:/Aeve/aeve_read_cli.py --file {file_path} --lang {lang} --marker {marker}"
        os.system(cmd_str)
        
    elif cmd == "edit":
        file_path = sys.argv[2]
        lang = sys.argv[3]
        marker = sys.argv[4]
        old_file = sys.argv[5]
        new_file = sys.argv[6]
        cmd_str = f"python d:/Aeve/aeve_edit_cli.py --file {file_path} --lang {lang} --marker {marker} --last-known-file {old_file} --new-code-file {new_file}"
        os.system(cmd_str)

if __name__ == "__main__":
    asyncio.run(main())
