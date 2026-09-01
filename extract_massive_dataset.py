import json

log_file = r"C:\Users\Shivali Choudhary\.gemini\antigravity\brain\8c5feab9-3239-455f-b4fb-6359944e404f\.system_generated\logs\transcript_full.jsonl"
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
    
symptoms = json.loads(json_str)

with open('d:/Aeve/dataset_all_symptoms.json', 'w', encoding='utf-8') as f:
    json.dump(symptoms, f, indent=2)

print(f"Saved {len(symptoms)} blind symptoms to dataset_all_symptoms.json!")
