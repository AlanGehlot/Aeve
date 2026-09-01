import pathlib

content = pathlib.Path(r'D:\Aeve\thinking\prompt_engine.py').read_text(encoding='utf-8')

old_imports = '''from thinking.prompts import (
    XML_IDENTITY,
    XML_REASONING,
    XML_ARCHITECTURAL_WISDOM,
    XML_MULTI_AGENT,
    XML_TERMINAL_RULES,
    XML_PLANNING_MODE,
    XML_QUESTION_MODE,
    XML_EXECUTION_MODE,
    XML_DIRECT_MODE,
    XML_TRADEOFF_MODE,
    XML_TOOL_GUIDELINES,
    XML_ASK_RULES,
    XML_MEMORY_KNOWLEDGE,
    XML_CRAFT_RULES,
    XML_PLAN_ARTIFACT,
    XML_WALKTHROUGH,
    XML_RICH_FORMATTING,
)'''

new_imports = '''from thinking.prompts import (
    XML_IDENTITY,
    XML_REASONING,
    XML_ARCHITECTURAL_WISDOM,
    XML_MULTI_AGENT,
    XML_TERMINAL_RULES,
    XML_PLANNING_MODE,
    XML_QUESTION_MODE,
    XML_EXECUTION_MODE,
    XML_DIRECT_MODE,
    XML_TRADEOFF_MODE,
    XML_TOOL_GUIDELINES,
    XML_ASK_RULES,
    XML_MEMORY_KNOWLEDGE,
    XML_CRAFT_RULES,
    XML_PLAN_ARTIFACT,
    XML_WALKTHROUGH,
    XML_RICH_FORMATTING,
    XML_USER_INFO,
    XML_CAPABILITIES,
    XML_MESSAGING,
    XML_SLASH_COMMANDS,
    XML_PLANNING_ARTIFACTS
)'''

content = content.replace(old_imports, new_imports)

old_build = '''    def build_output_prompt(project_rules: str = "", direct: bool = False) -> str:
        """
        direct=True means triage sent this task straight to execution with no
        research phase in front of it. The prompt then carries <direct_mode>,
        which tells the model to do its own reading instead of expecting a
        handoff - without it, models trained on the two-phase flow would wait
        for findings that are never coming.
        """
        prompt_parts = [
            XML_IDENTITY,
            XML_REASONING,
            XML_TOOL_GUIDELINES,
            XML_ASK_RULES,
            XML_TERMINAL_RULES,
            XML_EXECUTION_MODE,
        ]
        if direct:
            prompt_parts.append(XML_DIRECT_MODE)

        prompt_parts.append(XML_MEMORY_KNOWLEDGE)
        prompt_parts.extend([XML_CRAFT_RULES, XML_WALKTHROUGH, XML_RICH_FORMATTING])'''

new_build = '''    def build_output_prompt(project_rules: str = "", direct: bool = False) -> str:
        prompt_parts = [
            XML_IDENTITY,
            XML_USER_INFO,
            XML_CAPABILITIES,
            XML_MULTI_AGENT,
            XML_MESSAGING,
            XML_MEMORY_KNOWLEDGE,
            XML_PLAN_ARTIFACT, # This is actually XML_ARTIFACTS in our new naming convention, mapped to XML_PLAN_ARTIFACT
            XML_SLASH_COMMANDS,
            XML_PLANNING_MODE,
            XML_PLANNING_ARTIFACTS,
            XML_CRAFT_RULES, # This is <guidelines>
            XML_REASONING,   # This is <communication_style>
        ]'''

content = content.replace(old_build, new_build)
pathlib.Path(r'D:\Aeve\thinking\prompt_engine.py').write_text(content, encoding='utf-8')
print("Patched prompt_engine.py to use the new Antigravity architecture blocks!")
