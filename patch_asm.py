import re

with open(r'd:\Aeve\c2e_web.py', 'r', encoding='utf-8') as f:
    content = f.read()

old_fallback = '''            if s.startswith(("def ", "async def ", "class ")):
                nm = s.split("(")[0].split(":")[0].split()[-1]
                stack.append((ind, nm))'''

new_fallback = '''            if s.startswith(("def ", "async def ", "class ")):
                nm = s.split("(")[0].split(":")[0].split()[-1]
                stack.append((ind, nm))
            elif s.endswith(":") and " " not in s and len(s) > 1:
                # Assembly / C Label fallback! (e.g. "_start:")
                nm = s[:-1]
                stack.append((ind, nm))'''

content = content.replace(old_fallback, new_fallback)

with open(r'd:\Aeve\c2e_web.py', 'w', encoding='utf-8') as f:
    f.write(content)
