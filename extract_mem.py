import json

log_file = r"C:\Users\Shivali Choudhary\.gemini\antigravity\brain\52c6f193-74cd-4bba-ba3c-6c9404c30e79\.system_generated\logs\transcript_full.jsonl"
with open(log_file, 'r', encoding='utf-8') as f:
    for line in f:
        data = json.loads(line)
        if data.get('type') in ('USER_INPUT', 'PLANNER_RESPONSE'):
            content = data.get('content', '')
            if '3 layer' in content.lower() or '3_layer' in content.lower() or 'three layer' in content.lower():
                print(f"[{data.get('source')}]")
                print(content.strip())
                print('-'*80)
