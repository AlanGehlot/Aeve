import re
with open('d:/Aeve/thinking/prompts.py', 'r', encoding='utf-8') as f:
    text = f.read()

text = re.sub(r'=== BUG-FINDING VIA DAG ===.*?=== END BUG-FINDING VIA DAG ===\n?', '', text, flags=re.DOTALL)
text = re.sub(r'=== MANDATORY BUG-HUNT FLOW.*?Do exactly what the task asks and nothing more; ignore unrelated broken code\. Summarize the changed files when done\.\n?', '', text, flags=re.DOTALL)
text = re.sub(r'> \*\*BUG TASKS - ORCHESTRATOR ONLY \(FORCED\):\*\*.*?> \*\*DAG Architecture Planning:\*\*', '> **DAG Architecture Planning:**', text, flags=re.DOTALL)

text = text.replace('aeve_blackboard', 'data contract')
text = text.replace('OR fan out a bug-finding DAG (see BUG-FINDING VIA DAG) when you want parallel per-suspect verification and fixes.', '')
text = text.replace('OR fan out a bug-finding DAG to investigate several suspects in parallel, especially if the user asks for subagents.', '')
text = text.replace('you MAY instead fan out a bug-finding DAG (see BUG-FINDING VIA DAG)', 'you should fix it')

with open('d:/Aeve/thinking/prompts.py', 'w', encoding='utf-8') as f:
    f.write(text)
