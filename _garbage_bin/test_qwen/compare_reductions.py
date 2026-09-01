import requests
import time
import json
import re

# Simulate a full, unpruned run with a massive tool output
unpruned_tool_output = "\n".join([f"def check_diagonal_{i}(x, y):\n    return True" for i in range(500)])
unpruned_tool_output += "\n# BUG: check_diagonal_124 is missing collision check"

raw_context = f"""
SYSTEM: You are an expert Python engineer.
USER TASK: Fix the bug where the Queen can jump over pieces.

ASSISTANT THOUGHT: I need to check the board logic. The queen should move diagonally but it's missing collision checks. I will read src/board.py.
ASSISTANT TOOL CALL: {{"name": "aeve_read", "arguments": {{"file": "src/board.py"}}}}
TOOL OUTPUT: {unpruned_tool_output}

ASSISTANT THOUGHT: Ah, on line 124, the `check_diagonal` function doesn't verify if the path is clear. I will patch it.
ASSISTANT TOOL CALL: {{"name": "aeve_edit", "arguments": {{"file": "src/board.py", "batches": [3]}}}}
TOOL OUTPUT: Successfully applied 1 edit to src/board.py.
"""

def count_approx_tokens(text):
    # A standard rough estimate: 1 token ~= 4 characters
    return len(text) // 4

print("=== BASELINE (No Reduction) ===")
baseline_tokens = count_approx_tokens(raw_context)
print(f"Raw Context Length: {len(raw_context)} characters")
print(f"Estimated Tokens: ~{baseline_tokens} tokens\n")

print("=== REDUCTION 1 (Pruning/Truncation ONLY) ===")
# Simulate Aeve's `compact_messages` logic (stripping massive tool outputs)
def truncate_tool_output(match):
    original_text = match.group(1)
    if len(original_text) > 100:
        return f"TOOL OUTPUT: [Output elided to save tokens. Original length: {len(original_text)} chars]"
    return match.group(0)

pruned_context = re.sub(r'TOOL OUTPUT: (.*?)(?=\n\n|\Z)', truncate_tool_output, raw_context, flags=re.DOTALL)
pruned_tokens = count_approx_tokens(pruned_context)
print(f"Pruned Context Length: {len(pruned_context)} characters")
print(f"Estimated Tokens: ~{pruned_tokens} tokens")
print(f"Savings vs Baseline: {(1 - pruned_tokens/baseline_tokens)*100:.1f}%\n")


print("=== REDUCTION 2 (Qwen 0.5B Summarizer) ===")
prompt = f"""You are a strict data extractor. Read the following conversation and extract the facts into JSON.
Do not write any prose. Output ONLY valid JSON matching this schema exactly. Do NOT output placeholder values, use the actual facts from the text.
{{
  "files_edited": ["array of actual file paths modified in the text"],
  "current_goal": "short description of the goal",
  "actions_taken": ["short description of what action was taken"]
}}

CONVERSATION:
{pruned_context}
"""

start_time = time.time()
try:
    response = requests.post("http://localhost:11434/api/generate", json={
        "model": "qwen2.5:0.5b",
        "prompt": prompt,
        "format": "json",
        "stream": False,
        "options": {
            "temperature": 0.0
        }
    })
    end_time = time.time()
    
    if response.status_code == 200:
        data = response.json()
        qwen_output = data.get("response", "")
        qwen_tokens = count_approx_tokens(qwen_output)
        print(f"Latency: {end_time - start_time:.3f} seconds")
        print(f"Qwen Output Tokens: ~{qwen_tokens} tokens")
        print(f"Savings vs Reduction 1 (Pruned): {(1 - qwen_tokens/pruned_tokens)*100:.1f}%")
        print(f"Savings vs Baseline: {(1 - qwen_tokens/baseline_tokens)*100:.1f}%\n")
        print("Output payload:")
        print(qwen_output)
    else:
        print(f"Error: {response.text}")
except Exception as e:
    print(f"Failed to connect to Ollama: {e}")
