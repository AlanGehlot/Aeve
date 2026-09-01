import os
import platform
import bootstrap
from thinking.prompts import (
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
)

class PromptEngine:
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
            tool_list_str = "\n".join(f"- {t}" for t in sorted(tools))
            tools_xml = f"<available_tools>\nThe following tools are loaded and available to you right now:\n{tool_list_str}\n</available_tools>\n"
        except Exception:
            tools_xml = ""

        return f"""<system_context>\nThe USER's OS is {os_info}.\nCurrent Working Directory: {cwd}\nApp Data Directory: {app_dir}\n</system_context>\n\n{tools_xml}"""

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
        if project_rules: parts.append(f"<project_rules>\n{project_rules}\n</project_rules>")
        parts.append(PromptEngine._build_system_context(phase="research", allow_sub_agents=allow_sub_agents))
        return "\n\n".join(parts)

    @staticmethod
    def build_output_prompt(project_rules: str = "", direct: bool = False, allow_sub_agents: bool = True) -> str:
        parts = PromptEngine._get_master_prompt()
        if project_rules: parts.append(f"<project_rules>\n{project_rules}\n</project_rules>")
        parts.append(PromptEngine._build_system_context(phase="execution", allow_sub_agents=allow_sub_agents))
        return "\n\n".join(parts)

    @staticmethod
    def build_tradeoff_prompt(project_rules: str = "") -> str:
        parts = PromptEngine._get_master_prompt()
        if project_rules: parts.append(f"<project_rules>\n{project_rules}\n</project_rules>")
        parts.append(PromptEngine._build_system_context(phase="tradeoff", allow_sub_agents=False))
        return "\n\n".join(parts)

    @staticmethod
    def _grounding_rules() -> str:
        return ""
    
    @staticmethod
    def _from_json(phase: str, params: dict) -> str:
        return ""
