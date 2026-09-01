import json

log_file = r"C:\Users\Shivali Choudhary\.gemini\antigravity\brain\52c6f193-74cd-4bba-ba3c-6c9404c30e79\.system_generated\logs\transcript_full.jsonl"
messages = []

with open(log_file, 'r', encoding='utf-8') as f:
    for line in f:
        data = json.loads(line)
        if data.get('type') in ('USER_INPUT', 'PLANNER_RESPONSE'):
            content = data.get('content', '')
            if data.get('type') == 'PLANNER_RESPONSE' and not content:
                content = "<Executed Tools>"
            
            messages.append({
                'source': data.get('source'),
                'content': content.strip(),
                'created_at': data.get('created_at')
            })

target_snippets = [
    "read my aeve_Flow it have custom cpg what if we generate custom cpg",
    "make our overlapper support %variable% etc since we are matching structure",
    "RUN A VARAIBLE FROM START TO END OF THAT FUNC AND IF THERE IS LIKE X+Y = Z",
    "On the Aeve_web numbers. Hit@10 53.8% on the hold-out is measuring something narrower"
]

target_indices = []
for i, msg in enumerate(messages):
    for snip in target_snippets:
        if snip in msg['content']:
            target_indices.append(i)

with open('C:/Users/Shivali Choudhary/.gemini/antigravity/brain/52c6f193-74cd-4bba-ba3c-6c9404c30e79/memory_dump.md', 'w', encoding='utf-8') as out:
    out.write("# Conversation Memory Dump (+/- 3 Turns)\n\n")
    
    for idx in target_indices:
        out.write(f"## Target Message\n\n")
        start = max(0, idx - 6)
        end = min(len(messages), idx + 7)
        
        for j in range(start, end):
            msg = messages[j]
            role = "USER" if msg['source'] == 'USER_EXPLICIT' else "MODEL"
            prefix = ">>> " if j == idx else ""
            out.write(f"### {prefix}{role} ({msg['created_at']})\n")
            content = msg['content']
            out.write(f"{content}\n\n")
        out.write("---\n\n")
        
print("Wrote memory_dump.md to artifacts")
