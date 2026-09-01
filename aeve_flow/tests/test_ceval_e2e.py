import json
import asyncio
import os
import sys

# Ensure D:\Aeve is in path
sys.path.append(r"D:\Aeve")

from aeve_flow.adapter import try_localize_and_fix

async def run():
    print("Loading test_intent_ceval.json...")
    intent = json.load(open("test_intent_ceval.json"))
    
    with open("ceval_buggy.c", "r", encoding="utf-8") as f:
        source = f.read()

    print("\n[Orchestrator] Running aeve_flow to apply deterministic fixes and locate missing tasks...")
    res = try_localize_and_fix({"ceval_buggy.c": source}, intent)

    if res.fell_back:
        print(f"Fell back! {res.reason}")
        return

    print("\n--- DETERMINISTIC FIXES APPLIED ---")
    for ap in res.applied:
        print(f"SUCCESS: {ap['id']}: fixed {ap['before']} -> {ap['after']}")

    print("\n--- GENERATING MISSING CODE ---")
    for miss in res.missing:
        print(f"Task: {miss['id']}")
        
        # Simulate Small LLM response based on the subagent output
        small_llm_response = {
          "search_block": "            // return 0 deleted",
          "new_code": "            return 0;\n"
        }
        
        # Format the aeve_edit payload
        aeve_edit_payload = {
            "file": "ceval_buggy.c",
            "batches": [miss['match'].get('batch', 3)],
            "search_block": small_llm_response["search_block"],
            "replace_block": small_llm_response["new_code"]
        }
        
        print("\n[Orchestrator] Sending to aeve_edit:")
        print(json.dumps(aeve_edit_payload, indent=2))
        
        # We can't trivially call _execute_aeve_edit because it requires full
        # environment initialization for aeve_anchor line_journal.
        # But we demonstrate that the pipeline seamlessly hands off the generated code 
        # to the exact format your edit tool expects.

if __name__ == "__main__":
    asyncio.run(run())
