import os
import time
import json

brain_dir = r"C:\Users\Shivali Choudhary\.gemini\antigravity\brain"
print("Token counter initialized. Waiting for a new subagent to spawn...")

existing_dirs = set(os.listdir(brain_dir))

def estimate_tokens(text):
    return int(len(str(text)) / 3.5)

target_log = None
read_lines = 0
total_in = 0
total_out = 0

while not target_log:
    current_dirs = set(os.listdir(brain_dir))
    new_dirs = current_dirs - existing_dirs
    for d in new_dirs:
        log_path = os.path.join(brain_dir, d, ".system_generated", "logs", "transcript.jsonl")
        target_log = log_path
        print(f"\n[TOKEN TRACKER] Attached to new subagent: {d}")
        break
    time.sleep(1)

while True:
    if os.path.exists(target_log):
        with open(target_log, 'r', encoding='utf-8') as f:
            lines = f.readlines()
        
        for line in lines[read_lines:]:
            try:
                data = json.loads(line)
                text_content = data.get("content", "") + data.get("thinking", "") + json.dumps(data.get("tool_calls", []))
                if data.get("source") == "MODEL":
                    total_out += estimate_tokens(text_content)
                else:
                    total_in += estimate_tokens(text_content)
            except Exception as e:
                pass
        
        if len(lines) > read_lines:
            read_lines = len(lines)
            print(f"[TOKEN TRACKER] IN: ~{total_in} | OUT: ~{total_out} | TOTAL RUNNING COST: ~{total_in + total_out} tokens")
    
    time.sleep(1.5)
