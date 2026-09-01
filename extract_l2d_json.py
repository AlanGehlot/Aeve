import json

log_file = r"C:\Users\Shivali Choudhary\.gemini\antigravity\brain\1a7d8306-5499-462c-9dbf-e0350db13f58\.system_generated\logs\transcript_full.jsonl"
with open(log_file, 'r', encoding='utf-8') as f:
    lines = f.readlines()

last_msg = json.loads(lines[-1])['content']
if '```json' in last_msg:
    json_str = last_msg.split('```json')[1].split('```')[0].strip()
elif '```' in last_msg:
    json_str = last_msg.split('```')[1].split('```')[0].strip()
else:
    json_str = last_msg
    
with open('d:/Aeve/subagent_l2d_symbolic.json', 'w', encoding='utf-8') as f:
    f.write(json_str)

print("Saved cleanly from full transcript!")
