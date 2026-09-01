import pathlib
content = pathlib.Path('thinking/output_orchestrator.py').read_text(encoding='utf-8')
content = content.replace('relevant = await relevant_code_for(task, 6)', 'relevant = "" # bypassed relevant_code_for')
pathlib.Path('thinking/output_orchestrator.py').write_text(content, encoding='utf-8')
