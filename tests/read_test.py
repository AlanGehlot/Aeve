import json
path = r'C:\Users\Shivali Choudhary\.gemini\antigravity\brain\2974c223-8b0c-4779-9b91-7ec26a583023\.system_generated\logs\transcript_full.jsonl'
with open(path, 'r', encoding='utf-8') as f:
    for line in f:
        d = json.loads(line)
        if d.get('type') == 'PLANNER_RESPONSE':
            tool_calls = d.get('tool_calls', [])
            if tool_calls:
                print(f"Tool call: {tool_calls[0]['name']} - {tool_calls[0].get('args', {}).get('toolSummary', '')}")
        elif d.get('type') == 'MESSAGE' and d.get('source') == 'MODEL':
            print(f"Message to user: {d.get('content', '')}")
