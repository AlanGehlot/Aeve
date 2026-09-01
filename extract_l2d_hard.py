import json

log_file = r"C:\Users\Shivali Choudhary\.gemini\antigravity\brain\bce1ae88-81fe-4c66-9a99-9b5f27faa104\.system_generated\logs\transcript_full.jsonl"
with open(log_file, 'r', encoding='utf-8') as f:
    lines = f.readlines()

# Find the last MODEL response
model_msg = None
for line in reversed(lines):
    data = json.loads(line)
    if data.get('source') == 'MODEL' and 'content' in data:
        model_msg = data['content']
        break

if not model_msg:
    print("No MODEL message found!")
    exit(1)

if '```json' in model_msg:
    json_str = model_msg.split('```json')[1].split('```')[0].strip()
elif '```' in model_msg:
    json_str = model_msg.split('```')[1].split('```')[0].strip()
else:
    json_str = model_msg.strip()
    
with open('d:/Aeve/subagent_l2d_hard.json', 'w', encoding='utf-8') as f:
    f.write(json_str)

print("Saved cleanly from full transcript!")
