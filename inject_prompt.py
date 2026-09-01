import pathlib

content = pathlib.Path(r'D:\Aeve\thinking\prompts.py').read_text(encoding='utf-8')

old_prompt = '''8. eve_edit
   - Usage: For one scoped change in ONE file using batch coordinates from eve_read.'''

new_prompt = '''8. write_file
   - Usage: Create a brand new file or overwrite an existing file entirely. Do NOT use this to make small edits to large existing files.
   - Example: {"file": "src/new_script.py", "content": "print('hello world')\\n"}

9. eve_edit
   - Usage: For one scoped change in ONE file using batch coordinates from eve_read.'''

if old_prompt in content:
    content = content.replace(old_prompt, new_prompt)
    # Also fix the numbering
    content = content.replace('9. multi_edit', '10. multi_edit')
    content = content.replace('10. eve_flow', '11. eve_flow')
    pathlib.Path(r'D:\Aeve\thinking\prompts.py').write_text(content, encoding='utf-8')
    print("Added write_file to prompts.py")
else:
    print("Failed to find injection point in prompts.py")
