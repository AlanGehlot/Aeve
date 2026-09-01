import pathlib
content = pathlib.Path('aeve_server.py').read_text(encoding='utf-8')
content = content.replace('name="startup-prewarm"', 'name="project-prewarm"')
pathlib.Path('aeve_server.py').write_text(content, encoding='utf-8')
print("Replaced in aeve_server.py")
