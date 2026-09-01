import pathlib
content = pathlib.Path(r'D:\Aeve\thinking\prompts.py').read_text(encoding='utf-8')

old_rule = '''- No placeholders. Code you leave behind must be complete - no TODO stubs,
  no "implement later", no hardcoded values standing in for real logic.'''

new_rule = '''- No placeholders. Code you leave behind must be complete - no TODO stubs,
  no "implement later", no hardcoded values standing in for real logic.
- Informational Tasks: If the user asks a simple question (e.g. "how to run it",
  "explain this"), DO NOT write test scripts, compile code, or perform rigorous
  verification loops. Just read the relevant files and answer immediately.'''

content = content.replace(old_rule, new_rule)
pathlib.Path(r'D:\Aeve\thinking\prompts.py').write_text(content, encoding='utf-8')
print("Patched prompts.py with Informational Tasks rule!")
