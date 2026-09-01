import pathlib

content = pathlib.Path(r'D:\Aeve\thinking\prompts.py').read_text(encoding='utf-8')

old_fs = '''- **How to use it:** When you need to find where a piece of logic lives but don't know the exact file path. It is AST-aware and very accurate.'''

new_fs = '''- **How to use it:** When you need to find where a piece of logic lives but don't know the exact file path. It is AST-aware and very accurate.
  - *Suggestion:* ind_symbol only returns the location and signature. You should typically follow it up with eve_read on that specific file/marker to actually read the implementation logic!'''

if old_fs in content:
    content = content.replace(old_fs, new_fs)
    pathlib.Path(r'D:\Aeve\thinking\prompts.py').write_text(content, encoding='utf-8')
    print("Injected suggestion successfully.")
else:
    print("Could not find anchor text.")
