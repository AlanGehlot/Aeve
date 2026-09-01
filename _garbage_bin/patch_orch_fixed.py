import pathlib
import re

content = pathlib.Path(r'D:\Aeve\thinking\output_orchestrator.py').read_text(encoding='utf-8')

# We want to replace the block:
# if history:
#     ...
#     for m in history:
#         ...
#         messages.append(...)
pattern = re.compile(r'if history:.*?messages\.append\(\{"role": m\["role"\], "content": formatted_content\}\)', re.DOTALL)

new_block = '''# The user's intended architecture: DO NOT send the raw history
        # to the Main LLM. Rely on the Expanded Prompt + Memory Context instead.
        pass'''

content, num_subs = pattern.subn(new_block, content)
print(f"output_orchestrator.py replaced {num_subs} times")

pathlib.Path(r'D:\Aeve\thinking\output_orchestrator.py').write_text(content, encoding='utf-8')
