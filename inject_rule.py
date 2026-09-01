import pathlib

content = pathlib.Path(r'D:\Aeve\thinking\prompts.py').read_text(encoding='utf-8')

new_rule = '''
# Test Execution & Scope Policy
- ONLY test and fix what you have been explicitly told to fix.
- You DO NOT care about other pre-existing bugs or failing tests in the codebase, unless they directly interfere with the current task.
- Do NOT waste time running A/B regression suites, flipping code back and forth, or grepping test files just to prove that unrelated failing tests aren't your fault. Ignore them and complete the task.

# Available Tools & Capabilities'''

if '# Available Tools & Capabilities' in content:
    content = content.replace('# Available Tools & Capabilities', new_rule)
    pathlib.Path(r'D:\Aeve\thinking\prompts.py').write_text(content, encoding='utf-8')
    print("Injected rule successfully.")
else:
    print("Could not find anchor text.")
