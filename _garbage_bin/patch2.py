for file in [r'd:\Aeve\thinking\prompts_patched.py', r'd:\Aeve\thinking\prompts.py']:
    content = open(file, 'r', encoding='utf-8').read()
    new_line = '- `aeve_flow` (e.g. `{"file": "x.py", "intent": {"requirement": "Fix it", "language": "python", "expectations": [...]}}`): Auto-fix logic/structure via Semantic CPG & local LLM (Qwen).'
    content = content.replace(
        '- `ls` / `glob`',
        new_line + '\n- `ls` / `glob`'
    )
    open(file, 'w', encoding='utf-8').write(content)
print('Done!')
