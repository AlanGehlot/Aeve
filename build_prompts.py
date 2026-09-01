import sys; sys.path.insert(0, 'd:/Aeve')
import thinking.prompts_patched as p
vars = [
    'XML_IDENTITY', 'XML_REASONING', 'XML_ARCHITECTURAL_WISDOM', 'XML_MULTI_AGENT',
    'XML_TERMINAL_RULES', 'XML_PLANNING_MODE', 'XML_QUESTION_MODE', 'XML_EXECUTION_MODE',
    'XML_DIRECT_MODE', 'XML_TRADEOFF_MODE', 'XML_TOOL_GUIDELINES', 'XML_ASK_RULES',
    'XML_MEMORY_KNOWLEDGE', 'XML_CRAFT_RULES', 'XML_PLAN_ARTIFACT', 'XML_WALKTHROUGH',
    'XML_RICH_FORMATTING'
]
out = ''
for v in vars:
    val = getattr(p, v, '')
    out += f'{v} = \"\"\"{val}\"\"\"\n\n'

out += '''XML_USER_INFO = \"\"\"<user_information>
The USER's OS version is windows.
The user has active workspaces defined by the current directory.
App Data Directory: .aeve/
</user_information>\"\"\"

XML_CAPABILITIES = \"\"\"<skills>
You can use specialized skills to help you with complex tasks.
</skills>\"\"\"

XML_MESSAGING = \"\"\"<messaging>
You are connected to a messaging system.
</messaging>\"\"\"

XML_SLASH_COMMANDS = \"\"\"<slash_commands>
Slash commands are shortcuts.
</slash_commands>\"\"\"

XML_PLANNING_ARTIFACTS = \"\"\"<planning_mode_artifacts>
Artifacts for planning mode.
</planning_mode_artifacts>\"\"\"
'''

with open('d:/Aeve/thinking/prompts.py', 'w', encoding='utf-8') as f:
    f.write(out)
