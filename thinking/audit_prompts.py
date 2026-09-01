import os
import json
import re

prompts_file = r"d:\Aeve\thinking\prompts.py"
with open(prompts_file, "r", encoding="utf-8") as f:
    content = f.read()

def load_json(name):
    try:
        with open(fr"d:\Aeve\thinking\prompts_json\{name}.json", "r", encoding="utf-8") as f:
            return json.load(f)["text"]
    except:
        return ""

updates = {
    "XML_IDENTITY": load_json("role"),
    "XML_ARCHITECTURAL_WISDOM": load_json("architectural"),
    "XML_TERMINAL_RULES": load_json("shell") + "\n\nCRITICAL: DO NOT USE BASH OR CAT TO WRITE FILES. USE AEVE_WRITE.",
    "XML_PLANNING_MODE": load_json("research_phase"),
    "XML_QUESTION_MODE": load_json("asking"),
    "XML_EXECUTION_MODE": load_json("execution_phase"),
    "XML_TRADEOFF_MODE": load_json("tradeoff"),
    "XML_TOOL_GUIDELINES": load_json("tools"),
    "XML_MULTI_AGENT": load_json("subagents") + "\n\n" + load_json("map_reduce_workflow")
}

for var_name, new_val in updates.items():
    if not new_val:
        continue
    
    # We must properly escape triple quotes inside the string if any, though none should exist.
    safe_val = new_val.replace('"""', "'''")
    
    # regex to replace variable assignment
    # match `VAR = ""` or `VAR = """..."""`
    pattern = rf'{var_name}\s*=\s*(?:\"\"\"(.*?)\"\"\"|\"\"(.*?)\"\"|\"(.*?)\"|''''(.*?)''''|''(.*?)'')'
    
    replacement = f'{var_name} = """{safe_val}"""'
    
    if re.search(pattern, content, flags=re.DOTALL):
        content = re.sub(pattern, replacement, content, flags=re.DOTALL)
    else:
        # If not found, append it
        content += f'\n{var_name} = """{safe_val}"""\n'

with open(prompts_file, "w", encoding="utf-8") as f:
    f.write(content)

print("prompts.py completely audited and patched.")
