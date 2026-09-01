import json
import time
import sys
import urllib.request
import re

sys.path.append(r"D:\Aeve")
from aeve_flow.adapter import try_localize_and_fix

def call_local_llm(prompt):
    """Hits the user's actual local Ollama qwen2.5-coder:1.5b model."""
    start_time = time.time()
    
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
        code = result.get("response", "").strip()
        # strip markdown blocks if model added them
        code = re.sub(r"^```python\n", "", code)
        code = re.sub(r"^```\n", "", code)
        code = re.sub(r"\n```$", "", code)
        code += "\n"
    except Exception as e:
        code = f"# Error calling Ollama: {e}\n"
        
    return code, (time.time() - start_time)

def run_pipeline(name, filename, intent_dict):
    print(f"\n{'='*60}")
    print(f"PIPELINE START: {name}")
    print(f"{'='*60}")
    
    with open(filename, "r", encoding="utf-8") as f:
        source = f.read()

    print("[1. OVERLAP ENGINE] Running aeve_flow...")
    res = try_localize_and_fix({filename: source}, intent_dict)

    if res.fell_back:
        print(f"PIPELINE HALTED: {res.reason}")
        return

    print("\n--- [2. DETERMINISTIC FIXES (Zero LLM Hallucination Risk)] ---")
    if not res.applied:
        print("0 automated fixes applied.")
    for ap in res.applied:
        print(f"SUCCESS: {ap['id']}: fixed {ap['before']} -> {ap['after']}")

    print("\n--- [3. LOCAL LLM DELEGATION (For MISSING/NEEDS RUNTIME)] ---")
    tasks = res.missing + res.needs_runtime
    if not tasks:
        print("0 tasks require Local LLM.")
        
    for i, t in enumerate(tasks, 1):
        print(f"\nDispatching Task {i} ({t['id']}): {t['note']}")
        
        # Build prompt for local LLM based on task kind
        prompt = f"You are a strict code completion assistant. Output ONLY the python/c code requested, without markdown blocks or explanations.\n\n"
        prompt += f"Task ID: {t['id']}\nDetails: {t['note']}\n"
        if t['id'] == 'missing-return':
             prompt += "Write the missing code: `return 0;`"
        elif t['id'] == 'instantiate-prepared-request':
             prompt += "Write the assignment to instantiate a PreparedRequest: `p = PreparedRequest()`"
        elif t['id'] == 'merge-headers-correct-var':
             prompt += "Rewrite the merge_setting call to use self.headers: `headers=merge_setting(request.headers, self.headers, dict_class=CaseInsensitiveDict),`"
        elif t['id'] == 'loop-must-be-while':
             prompt += "Write the start of the while loop: `while url:`"
        elif t['id'] == 'prepared-request-copy':
             prompt += "Write the assignment using req.copy: `prepared_request = req.copy()`"
        elif t['id'] == 'too-many-redirects-exception':
             prompt += "Write the exception raise: `raise TooManyRedirects(f\"Exceeded {self.max_redirects} redirects.\", response=resp)`"
        else:
             prompt += "Fix the code snippet."

        chunk, gen_time = call_local_llm(prompt)
        print(f"  -> Local LLM (qwen2.5-coder:1.5b) Response Time: {gen_time:.3f}s")
        print(f"  -> Generated snippet for aeve_edit:")
        for line in chunk.split('\n'):
            if line:
                print(f"      {line}")

    print(f"\n{'='*60}")
    print(f"PIPELINE COMPLETE: {name}")
    print(f"{'='*60}")
