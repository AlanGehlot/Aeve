import json
import time
import sys

sys.path.append(r"D:\Aeve")
from aeve_flow.adapter import try_localize_and_fix

import urllib.request

def mock_local_llm_generation(task_id, note):
    """
    Calls the actual local Ollama model (qwen2.5-coder:1.5b) to generate the code snippet.
    """
    start_time = time.time()
    
    prompt = f"You are a strict code completion assistant. Output ONLY the python code requested, without markdown blocks or explanations.\n\n"
    if "new-func-signature" in task_id:
        prompt += "Write the signature for a function named `complex_ast_rewriter` that takes a single argument `node`. Then add an if-statement checking if `not isinstance(node, Piecewise)`. If true, return `node`. Finally, create a list named `stack` containing `node`."
    elif "new-func-dfs-loop" in task_id:
        prompt += "Assume the variable `stack` exists. Write a while loop that runs as long as `len(stack) > 0`. Inside, pop from `stack` into `current`. Then iterate over `current.args` with `child` and append `child` to `stack`. Use 4 spaces for the while loop indentation."
    else:
        prompt += "Assume `current` exists. Write an if-statement checking if `current.has(KroneckerDelta)`. If true, call `current.replace(KroneckerDelta, S.Zero)`. Use 8 spaces for the if statement indentation."
        
    data = json.dumps({
        "model": "qwen2.5-coder:1.5b",
        "prompt": prompt,
        "stream": False,
        "options": {"temperature": 0.0}
    }).encode("utf-8")
    
    req = urllib.request.Request("http://127.0.0.1:11434/api/generate", data=data, headers={"Content-Type": "application/json"})
    try:
        response = urllib.request.urlopen(req)
        result = json.loads(response.read().decode("utf-8"))
        code = result.get("response", "").strip() + "\n"
    except Exception as e:
        code = f"# Error calling Ollama: {e}\n"
        
    end_time = time.time()
    return code, (end_time - start_time)

def run():
    print("Loading test_intent_newfunc.json...")
    intent = json.load(open("test_intent_newfunc.json"))

    with open("sympy_buggy.py", "r", encoding="utf-8") as f:
        source = f.read()

    print("\n[Orchestrator] Running aeve_flow to identify MISSING components for the new function...")
    res = try_localize_and_fix({"sympy_buggy.py": source}, intent)

    print("\n--- RESULTS FROM SAFETY GRAPH ---")
    print(f"Total Missing Tasks to build complex function: {len(res.missing)}")
    
    print("\n--- STARTING LOCAL LLM IN SERIES ---")
    total_llm_time = 0.0
    generated_function = []
    
    for i, miss in enumerate(res.missing, 1):
        print(f"\nDispatching Task {i}: {miss['note']}")
        
        # In a real system, the prompt is tiny because it only asks for the specific missing block
        chunk, gen_time = mock_local_llm_generation(miss['id'], miss['note'])
        
        total_llm_time += gen_time
        generated_function.append(chunk)
        
        print(f"  -> Local LLM Response Time: {gen_time:.3f} seconds")
        print(f"  -> Generated Code Snippet:")
        for line in chunk.split('\n'):
            if line:
                print(f"      {line}")
                
    print(f"\n==================================================")
    print(f"COMPLETED BUILDING COMPLEX FUNCTION IN SERIES")
    print(f"Total Local LLM Generation Time: {total_llm_time:.3f} seconds")
    print(f"==================================================\n")
    
    print("Final Assembled Function for aeve_edit replace_block:")
    print("".join(generated_function))

if __name__ == "__main__":
    run()
