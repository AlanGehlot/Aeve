import pathlib
content = pathlib.Path('thinking/llm.py').read_text(encoding='utf-8')
if 'litellm.drop_params = True' not in content:
    content = content.replace('import litellm', 'import litellm\n    litellm.drop_params = True')
    pathlib.Path('thinking/llm.py').write_text(content, encoding='utf-8')
    print("Patched llm.py!")
else:
    print("Already patched!")
