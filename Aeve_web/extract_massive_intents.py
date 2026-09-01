import json

log_file = r"C:\Users\Shivali Choudhary\.gemini\antigravity\brain\eee9f86b-6a6d-4fea-b5f4-ee5e9e5de68f\.system_generated\logs\transcript_full.jsonl"
with open(log_file, 'r', encoding='utf-8') as f:
    lines = f.readlines()

model_msg = None
for line in reversed(lines):
    data = json.loads(line)
    if data.get('source') == 'MODEL' and 'content' in data:
        model_msg = data['content']
        break

if '```json' in model_msg:
    json_str = model_msg.split('```json')[1].split('```')[0].strip()
elif '```' in model_msg:
    json_str = model_msg.split('```')[1].split('```')[0].strip()
else:
    json_str = model_msg.strip()
    
intents = json.loads(json_str)

with open('d:/Aeve/Aeve_web/dataset_all_intents.json', 'w', encoding='utf-8') as f:
    json.dump(intents, f, indent=2)

print(f"Saved {len(intents)} intents to dataset_all_intents.json!")
