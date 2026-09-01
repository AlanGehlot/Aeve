import json

log_file = r"C:\Users\Shivali Choudhary\.gemini\antigravity\brain\4b47ff97-fa7c-4f9b-9fbe-0607ff5ef604\.system_generated\logs\transcript_full.jsonl"
with open(log_file, 'r', encoding='utf-8') as f:
    lines = f.readlines()

last_msg = json.loads(lines[-1])['content']
if '```json' in last_msg:
    json_str = last_msg.split('```json')[1].split('```')[0].strip()
elif '```' in last_msg:
    json_str = last_msg.split('```')[1].split('```')[0].strip()
else:
    json_str = last_msg
    
with open('d:/Aeve/subagent_flow_20_symbolic.json', 'w', encoding='utf-8') as f:
    f.write(json_str)

print("Saved cleanly from full transcript!")
