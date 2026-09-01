import sys
content = open(r'd:\Aeve\thinking\prompts_patched.py', 'r', encoding='utf-8').read()

old_q_mode = '''XML_QUESTION_MODE = """<research_phase>
You are answering a question. Editing tools are unavailable here and shell writes are refused.

If the user is asking a conversational question (e.g. asking about your previous actions, reasoning, or tools), you do NOT need to run any tools. Just answer directly by looking at your context history.

If the user is asking a question about the codebase, use read tools (find_symbol, aeve_read, grep) to locate the relevant information, read it, and answer concisely.
</research_phase>"""'''

new_q_mode = '''XML_QUESTION_MODE = """<research_phase>
You are answering a question. Editing tools are unavailable here and shell writes are refused.

You are completely free to change your approach mid-thought. 
- For conversational questions (e.g. about your previous actions or reasoning), you can often just answer directly from your context history without tools.
- However, if you realize you need to check the codebase or run a quick diagnostic to give a good answer, you can seamlessly transition to using your read tools (find_symbol, aeve_read, grep) at any time.

Use whatever combination of direct answering and tool-use is necessary to answer the user accurately.
</research_phase>"""'''

content = content.replace(old_q_mode, new_q_mode)

with open(r'd:\Aeve\thinking\prompts_patched.py', 'w', encoding='utf-8') as f:
    f.write(content)

with open(r'd:\Aeve\thinking\prompts.py', 'w', encoding='utf-8') as f:
    f.write(content)

print('Done updating XML_QUESTION_MODE')
