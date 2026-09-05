import os
import re

prompts_file = r"d:\Aeve\thinking\prompts.py"
with open(prompts_file, "r", encoding="utf-8") as f:
    content = f.read()

# Fix the specific syntax error
content = content.replace('</asking>""""<execution_phase>', '</asking>"""\nXML_EXECUTION_MODE = """<execution_phase>')

with open(prompts_file, "w", encoding="utf-8") as f:
    f.write(content)

print("Syntax error fixed.")
