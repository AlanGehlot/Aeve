import json, re

log_file = r"C:\Users\Shivali Choudhary\.gemini\antigravity\brain\52c6f193-74cd-4bba-ba3c-6c9404c30e79\.system_generated\logs\transcript_full.jsonl"
messages = []

with open(log_file, 'r', encoding='utf-8') as f:
    for line in f:
        data = json.loads(line)
        if data.get('type') in ('USER_INPUT', 'PLANNER_RESPONSE'):
            content = data.get('content', '')
            
            # STRIP CONTEXT SUMMARY
            content = re.sub(r'<CONTEXT_SUMMARY>.*?</CONTEXT_SUMMARY>', '', content, flags=re.DOTALL)
            
            if data.get('type') == 'PLANNER_RESPONSE' and not content.strip():
                continue
            
            messages.append({
                'source': data.get('source'),
                'content': content.strip(),
                'created_at': data.get('created_at'),
                'type': data.get('type')
            })

target_snippets = [
    "what if we generate custom cpg of those lines",
    "make our overlapper support %variable% etc",
    "CREATE A STANDARD LIBRABRY IN WHICH WE HAVE CUSTOM RANKER",
    "pipeline_massive.py lines 80"
]

target_indices = []
for i, msg in enumerate(messages):
    if msg['type'] == 'USER_INPUT':
        for snip in target_snippets:
            if snip in msg['content']:
                if i not in target_indices:
                    target_indices.append(i)

out_text = ""
for idx in target_indices:
    out_text += f"\n{'='*80}\n## TARGET MEMORY AROUND: {messages[idx]['created_at']}\n{'='*80}\n\n"
    start = max(0, idx - 6)
    end = min(len(messages), idx + 7)
    
    for j in range(start, end):
        msg = messages[j]
        role = "USER" if msg['type'] == 'USER_INPUT' else "MODEL"
        prefix = ">>> " if j == idx else ""
        content = msg['content']
        if role == "MODEL" and len(content) > 300:
            content = content[:300] + " ...[TRUNCATED]..."
        if role == "USER" and len(content) > 1000:
            content = content[:1000] + " ...[TRUNCATED]..."
            
        out_text += f"### {prefix}{role} ({msg['created_at']})\n{content}\n\n"

with open('memory_dump_final.txt', 'w', encoding='utf-8') as f:
    f.write(out_text)
