import pathlib
content = pathlib.Path('thinking/semantic_index.py').read_text(encoding='utf-8')
old_line = 'threading.Thread(target=_run, daemon=True).start()'
new_line = 'threading.Thread(target=_run, daemon=True, name="project-prewarm").start()'
if old_line in content:
    content = content.replace(old_line, new_line)
    pathlib.Path('thinking/semantic_index.py').write_text(content, encoding='utf-8')
    print("Replaced!")
else:
    print("Not found!")
