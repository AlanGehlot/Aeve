import pathlib

content = pathlib.Path(r'D:\Aeve\thinking\prompts.py').read_text(encoding='utf-8')

# Fix the escape sequences
content = content.replace(r'D:\Aeve\skills', r'D:\\Aeve\\skills')

# Add the missing constants at the end
missing_stubs = '''
# Legacy compatibility stubs for orchestrator.py
SYSTEM_PROMPT_THINKING = ""
SYSTEM_PROMPT_TRADEOFF = ""
'''

content += missing_stubs

pathlib.Path(r'D:\Aeve\thinking\prompts.py').write_text(content, encoding='utf-8')
print("Patched prompts.py with legacy stubs and fixed escape sequences!")
