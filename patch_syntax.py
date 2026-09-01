import re
path = 'd:/Aeve/thinking/web_locator.py'
with open(path, 'r', encoding='utf-8') as f:
    content = f.read()

content = content.replace('f"SYMPTOM:\n{symptom}"', 'f"SYMPTOM:\\n{symptom}"')

with open(path, 'w', encoding='utf-8') as f:
    f.write(content)
print("Fixed syntax")
