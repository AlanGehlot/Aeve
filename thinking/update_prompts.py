import os
import json
import re

prompts_file = r"d:\Aeve\thinking\prompts.py"
with open(prompts_file, "r", encoding="utf-8") as f:
    content = f.read()

# Load JSONs
with open(r"d:\Aeve\thinking\prompts_json\subagents.json", "r", encoding="utf-8") as f:
    subagents = json.load(f)["text"]

with open(r"d:\Aeve\thinking\prompts_json\map_reduce_workflow.json", "r", encoding="utf-8") as f:
    workflow = json.load(f)["text"]

with open(r"d:\Aeve\thinking\prompts_json\tools.json", "r", encoding="utf-8") as f:
    tools = json.load(f)["text"]

# Replace XML_MULTI_AGENT
new_multi_agent = 'XML_MULTI_AGENT = """' + subagents + '\n\n' + workflow + '"""'
content = re.sub(r'XML_MULTI_AGENT\s*=\s*"""(.*?)"""', new_multi_agent, content, flags=re.DOTALL)

# Let's also prepend the role to XML_IDENTITY
with open(r"d:\Aeve\thinking\prompts_json\role.json", "r", encoding="utf-8") as f:
    role = json.load(f)["text"]

# Replace XML_IDENTITY
new_identity = 'XML_IDENTITY = """' + role + '"""'
content = re.sub(r'XML_IDENTITY\s*=\s*"""(.*?)"""', new_identity, content, flags=re.DOTALL)

with open(prompts_file, "w", encoding="utf-8") as f:
    f.write(content)

print("prompts.py updated successfully.")
