import pathlib
import re

content = pathlib.Path(r'D:\Aeve\thinking\orchestrator.py').read_text(encoding='utf-8')

pattern = re.compile(r'if history:.*?messages\.append\(\{"role": m\["role"\], "content": formatted_content\}\)', re.DOTALL)

new_block = '''# DO NOT send the raw history to the Main LLM. Rely on the Expanded Prompt + Memory Context instead.
            pass'''

content, num_subs = pattern.subn(new_block, content)
print(f"orchestrator.py replaced {num_subs} times")

pathlib.Path(r'D:\Aeve\thinking\orchestrator.py').write_text(content, encoding='utf-8')
