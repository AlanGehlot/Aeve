import os
import asyncio
import sys
sys.path.insert(0, 'd:/Aeve')
from thinking.executor import execute_tool, _WORKSPACE_VAR
from aeve_graph.index import build

async def run_tools_test():
    test_file = "zero_overlap_test.py"
    abs_test_file = os.path.abspath(test_file)
    
    # 1. Regenerate the zero overlap file
    with open(abs_test_file, "w", encoding="utf-8") as f:
        f.write("# Dummy file for zero overlap edge case testing\n")
        
        # 500 noise functions that MIGHT have misleading words
        for i in range(500):
            f.write(f"def unrelated_tax_func_{i}():\n    tax = 0.0\n    return tax\n\n")
            
        # THE ZERO OVERLAP BUG (Buried in the middle)
        f.write("def x_99_processor(v):\n")
        f.write("    return v * 0.15\n\n")
        
        # 500 more noise functions
        for i in range(500, 1000):
            f.write(f"def unrelated_state_func_{i}():\n    state = True\n    return state\n\n")

    # 2. Add to git and rebuild the graph so the tools can see it natively
    print("Rebuilding graph for tools to use...")
    os.system(f"git add {test_file}")
    build('d:/Aeve', 'd:/Aeve/.aeve/graph.db', verbose=False, force_full=True)
    
    # Set the workspace so tools know where they are
    _WORKSPACE_VAR.set((os.path.abspath("d:/Aeve"), "aeve_core"))

    print("\n--- RUNNING THE 'AEVE_PRUNE' JSON TOOL EXACTLY AS AN AGENT WOULD ---")
    
    # We call the exact JSON tool with the exact arguments an agent would use
    result = await execute_tool("aeve_prune", {
        "file": test_file, 
        "query": "state tax multiplier"
    })
    
    print("\n=== TOOL RAW OUTPUT ===")
    print(result)

if __name__ == "__main__":
    asyncio.run(run_tools_test())
