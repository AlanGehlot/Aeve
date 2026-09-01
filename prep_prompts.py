import json
import os

with open(r'D:\SWE-bench-main\swe_lite_tests.json', encoding='utf-8') as f:
    data = json.load(f)

template = open(r'D:\Aeve\Aeve_web\flow_prompt_template.md', encoding='utf-8').read()

os.makedirs(r'D:\Aeve\swe_prompts', exist_ok=True)
os.makedirs(r'D:\Aeve\swe_intents', exist_ok=True)

batch_size = 20
for i in range(0, 300, batch_size):
    batch = data[i:i+batch_size]
    batch_idx = i // batch_size
    
    prompt = template + '\n\n# ======== THE REPORTS ======== \n\n'
    prompt += f'Return a JSON array of exactly {len(batch)} objects, one per id, in order. Nothing else.\n\n'
    
    for j, item in enumerate(batch):
        text = item['problem_statement']
        if len(text) > 3000:
            text = text[:3000] + '... [TRUNCATED]'
        prompt += f'**id {j}** ({item["instance_id"]}) - {text}\n\n'
        
    with open(f'D:/Aeve/swe_prompts/prompt_{batch_idx}.md', 'w', encoding='utf-8') as f:
        f.write(prompt)
print('Done!')
