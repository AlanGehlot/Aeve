import json
path = r'C:\Users\Shivali Choudhary\.gemini\antigravity\brain\3ad90a45-e746-42c5-8b4d-5a1bcacc4fa9\.system_generated\logs\transcript_full.jsonl'
with open(path, 'r', encoding='utf-8') as f:
    for line in f:
        d = json.loads(line)
        if d.get('type') == 'PLANNER_RESPONSE':
            tool_calls = d.get('tool_calls', [])
            if tool_calls:
                print(f"Tool call: {tool_calls[0]['name']} - {tool_calls[0].get('args', {}).get('toolSummary', '')}")
        elif d.get('type') == 'MESSAGE' and d.get('source') == 'MODEL':
            print(f"Message to user: {d.get('content', '')}")
