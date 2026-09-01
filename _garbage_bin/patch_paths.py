import pathlib

content = pathlib.Path(r'D:\Aeve\thinking\prompts.py').read_text(encoding='utf-8')

content = content.replace(r'D:\\Aeve\\skills\aeve-customizations\SKILL.md', 'D:/Aeve/skills/aeve-customizations/SKILL.md')
content = content.replace(r'D:\Aeve\skills\aeve-customizations\SKILL.md', 'D:/Aeve/skills/aeve-customizations/SKILL.md')
content = content.replace(r'D:\Aeve\skills\implementation-plan-maker\SKILL.md', 'D:/Aeve/skills/implementation-plan-maker/SKILL.md')
content = content.replace(r'D:\Aeve\skills\tool-usage-guide\SKILL.md', 'D:/Aeve/skills/tool-usage-guide/SKILL.md')

# Some backslashes might still exist from the first replacement
content = content.replace(r'D:\\Aeve\\skills\\implementation-plan-maker\\SKILL.md', 'D:/Aeve/skills/implementation-plan-maker/SKILL.md')
content = content.replace(r'D:\\Aeve\\skills\\tool-usage-guide\\SKILL.md', 'D:/Aeve/skills/tool-usage-guide/SKILL.md')

pathlib.Path(r'D:\Aeve\thinking\prompts.py').write_text(content, encoding='utf-8')
