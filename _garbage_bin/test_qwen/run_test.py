import requests
import time
import sys

# The simulated pruned context
context = """
SYSTEM: You are an expert Python engineer.
USER TASK: Fix the bug where the Queen can jump over pieces.

ASSISTANT THOUGHT: I need to check the board logic. The queen should move diagonally but it's missing collision checks. I will read src/board.py.
ASSISTANT TOOL CALL: {"name": "aeve_read", "arguments": {"file": "src/board.py"}}
TOOL OUTPUT: [Output elided to save tokens. Read 400 lines.]

ASSISTANT THOUGHT: Ah, on line 124, the `check_diagonal` function doesn't verify if the path is clear. I will patch it.
ASSISTANT TOOL CALL: {"name": "aeve_edit", "arguments": {"file": "src/board.py", "batches": [3]}}
TOOL OUTPUT: Successfully applied 1 edit to src/board.py.
"""

prompt = f"""You are a strict data extractor. Read the following conversation and extract the facts into JSON.
Do not write any prose. Output ONLY valid JSON matching this schema exactly. Do NOT output placeholder values, use the actual facts from the text.
{{
  "files_edited": ["array of actual file paths modified in the text"],
  "current_goal": "short description of the goal",
  "actions_taken": ["short description of what action was taken"]
}}

CONVERSATION:
{context}
"""

print("Sending request to Ollama (qwen2.5:0.5b)...")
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
        print(f"\n[LATENCY]: {end_time - start_time:.3f} seconds")
        print("\n[RESPONSE]:")
        print(data.get("response"))
    else:
        print(f"\n[ERROR]: {response.text}")
except Exception as e:
    print(f"\n[FAILED]: Could not connect to Ollama: {e}")
