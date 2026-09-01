import pathlib

content = pathlib.Path(r'D:\Aeve\thinking\prompt_engine.py').read_text(encoding='utf-8')

# We want to replace everything inside the class PromptEngine: ...
new_class = '''class PromptEngine:
    @staticmethod
    def _build_system_context(phase: str = "research", allow_sub_agents: bool = True) -> str:
        try:
            from thinking.executor import workspace_root
            cwd = workspace_root()
        except Exception:
            import os
            cwd = os.getcwd()
        import platform, bootstrap
        os_info = platform.system()
        app_dir = bootstrap.get_app_dir()
        
        try:
            from thinking.tool_registry import allowed_for_phase
            tools = allowed_for_phase(phase, allow_sub_agents)
            tool_list_str = "\\n".join(f"- {t}" for t in sorted(tools))
            tools_xml = f"<available_tools>\\nThe following tools are loaded and available to you right now:\\n{tool_list_str}\\n</available_tools>\\n"
        except Exception:
            tools_xml = ""

        return f"""<system_context>\\nThe USER's OS is {os_info}.\\nCurrent Working Directory: {cwd}\\nApp Data Directory: {app_dir}\\n</system_context>\\n\\n{tools_xml}"""

    @staticmethod
    def _get_master_prompt() -> list:
        return [
            XML_IDENTITY,
            XML_USER_INFO,
            XML_CAPABILITIES,
            XML_MULTI_AGENT,
            XML_MESSAGING,
            XML_MEMORY_KNOWLEDGE,
            XML_PLAN_ARTIFACT,
            XML_SLASH_COMMANDS,
            XML_PLANNING_MODE,
            XML_PLANNING_ARTIFACTS,
            XML_CRAFT_RULES,
            XML_REASONING,
        ]

    @staticmethod
    def build_thinking_prompt(project_rules: str = "", allow_sub_agents: bool = True, architectural: bool = False, skip_plan_format: bool = False, is_question: bool = False) -> str:
        parts = PromptEngine._get_master_prompt()
        if project_rules: parts.append(f"<project_rules>\\n{project_rules}\\n</project_rules>")
        parts.append(PromptEngine._build_system_context(phase="research", allow_sub_agents=allow_sub_agents))
        return "\\n\\n".join(parts)

    @staticmethod
    def build_output_prompt(project_rules: str = "", direct: bool = False) -> str:
        parts = PromptEngine._get_master_prompt()
        if project_rules: parts.append(f"<project_rules>\\n{project_rules}\\n</project_rules>")
        parts.append(PromptEngine._build_system_context(phase="execution", allow_sub_agents=False))
        return "\\n\\n".join(parts)

    @staticmethod
    def build_tradeoff_prompt(project_rules: str = "") -> str:
        parts = PromptEngine._get_master_prompt()
        if project_rules: parts.append(f"<project_rules>\\n{project_rules}\\n</project_rules>")
        parts.append(PromptEngine._build_system_context(phase="tradeoff", allow_sub_agents=False))
        return "\\n\\n".join(parts)

    @staticmethod
    def _grounding_rules() -> str:
        return ""
    
    @staticmethod
    def _from_json(phase: str, params: dict) -> str:
        return ""
'''

# Find where the class starts
idx = content.find("class PromptEngine:")
if idx != -1:
    new_content = content[:idx] + new_class
    pathlib.Path(r'D:\Aeve\thinking\prompt_engine.py').write_text(new_content, encoding='utf-8')
    print("Rewrote PromptEngine to unconditionally use the Universal Master Prompt Architecture!")
else:
    print("Could not find PromptEngine class.")
