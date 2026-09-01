import sys

# Read prompts_patched.py (has all the XML_* constants)
with open(r'd:\Aeve\thinking\prompts_patched.py', 'r', encoding='utf-8') as f:
    patched_content = f.read()

# Read the git prompts.py (has SYSTEM_PROMPT_THINKING and SYSTEM_PROMPT_TRADEOFF)
with open(r'd:\Aeve\thinking\prompts.py', 'r', encoding='utf-8') as f:
    git_content = f.read()

# The final prompts.py needs BOTH sets of exports:
# 1. All the XML_* constants from prompts_patched.py
# 2. The old SYSTEM_PROMPT_THINKING and SYSTEM_PROMPT_TRADEOFF from git

# Add XML_QUESTION_MODE if not already present
if 'XML_QUESTION_MODE' not in patched_content:
    patched_content += '''
XML_QUESTION_MODE = """<research_phase>
You are answering a question. Editing tools are unavailable here and shell writes are refused.

You are completely free to change your approach mid-thought. 
- For conversational questions about your previous actions or reasoning, you can often just answer directly from your context history without tools.
- However, if you realize you need to check the codebase or run a quick diagnostic to give a good answer, you can seamlessly transition to using your read tools (find_symbol, aeve_read, grep) at any time.

Use whatever combination of direct answering and tool-use is necessary to answer the user accurately.
</research_phase>"""
'''

# Combine: start with patched content, then append old aliases
combined = patched_content.rstrip() + "\n\n" + git_content.strip() + "\n"

with open(r'd:\Aeve\thinking\prompts.py', 'w', encoding='utf-8') as f:
    f.write(combined)

print("Rebuilt prompts.py with both XML_* and SYSTEM_PROMPT_* exports")
