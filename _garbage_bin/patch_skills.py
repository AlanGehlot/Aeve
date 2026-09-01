import pathlib
content = pathlib.Path(r'D:\Aeve\thinking\prompts.py').read_text(encoding='utf-8')

old_cap = '''XML_CAPABILITIES = """<skills>
You can use specialized 'skills' to help you with complex tasks. 
Available skills:
- aeve-customizations (D:\\Aeve\\skills\\aeve-customizations\\SKILL.md): Comprehensive guide and reference for the Aeve System Prompt and Customization Architecture.
</skills>"""'''

new_cap = '''XML_CAPABILITIES = """<skills>
You can use specialized 'skills' to help you with complex tasks. 
Available skills:
- aeve-customizations (D:\\Aeve\\skills\\aeve-customizations\\SKILL.md): Comprehensive guide and reference for the Aeve System Prompt and Customization Architecture.
- implementation-plan-maker (D:\\Aeve\\skills\\implementation-plan-maker\\SKILL.md): Master guide for creating Implementation Plans. Activate this skill when making architectural decisions.
- tool-usage-guide (D:\\Aeve\\skills\\tool-usage-guide\\SKILL.md): Comprehensive best practices and rules for using Aeve's core tools natively and safely.
</skills>"""'''

content = content.replace(old_cap, new_cap)
pathlib.Path(r'D:\Aeve\thinking\prompts.py').write_text(content, encoding='utf-8')
print("Patched XML_CAPABILITIES with new skills!")
