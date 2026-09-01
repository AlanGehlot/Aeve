import sys
content = open(r'd:\Aeve\thinking\prompts_patched.py', 'r', encoding='utf-8').read()

q_mode = '''XML_QUESTION_MODE = """<research_phase>
You are answering a question. Editing tools are unavailable here and shell writes are refused.

If the user is asking a conversational question (e.g. asking about your previous actions, reasoning, or tools), you do NOT need to run any tools. Just answer directly by looking at your context history.

If the user is asking a question about the codebase, use read tools (find_symbol, aeve_read, grep) to locate the relevant information, read it, and answer concisely.
</research_phase>"""
'''

if 'XML_QUESTION_MODE' not in content:
    content += '\n' + q_mode

with open(r'd:\Aeve\thinking\prompts_patched.py', 'w', encoding='utf-8') as f:
    f.write(content)

with open(r'd:\Aeve\thinking\prompts.py', 'w', encoding='utf-8') as f:
    f.write(content)

print('Done adding XML_QUESTION_MODE')
