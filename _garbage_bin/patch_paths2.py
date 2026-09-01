import pathlib
content = pathlib.Path(r'D:\Aeve\thinking\prompts.py').read_text(encoding='utf-8')
# Replace any variation of D: \ Aeve \ skills \
import re
content = re.sub(r'D:\\[\\]?Aeve\\[\\]?skills\\[\\]?', 'D:/Aeve/skills/', content)
content = content.replace(r'\SKILL.md', '/SKILL.md')
pathlib.Path(r'D:\Aeve\thinking\prompts.py').write_text(content, encoding='utf-8')
