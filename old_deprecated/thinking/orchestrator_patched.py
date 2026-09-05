from typing import Callable, Optional, Awaitable, List, Dict, Any
from dataclasses import dataclass
from thinking.tradeoff import generate_tradeoff_matrix, TradeOffMatrix
from memory.logger import get_logger
from config import ModelConfig, DEFAULT_CONFIG

logger = get_logger(__name__)

@dataclass
class ThinkingResult:
    decision_summary: str
    matrix: TradeOffMatrix
    chosen_option_index: Optional[int] = None
    messages: Optional[List[Dict[str, Any]]] = None

import json
import litellm
from thinking.tools import STATIC_TOOLS
from thinking.executor import execute_tool
from thinking.mcp_client import MCPClientManager
from thinking.prompts import SYSTEM_PROMPT_TRADEOFF, SYSTEM_PROMPT_THINKING
from thinking.rules_parser import get_project_rules
from ui_bridge import AeveUIBridge
import os

def is_error_result(tool_name: str, result: str) -> bool:
    if result.startswith("Error:") or result.startswith("Execution Error:"):
        return True
    if tool_name == "bash":
        if result.startswith("Exit Code: "):
            try:
                code_str = result.split("\n")[0].replace("Exit Code: ", "").strip()
                if code_str != "0":
                    return True
            except:
                pass
    if tool_name == "check_syntax":
        if result.startswith("Found ") and "issues:" in result:
            return True
        if result.startswith("Syntax Error:") or result.startswith("TypeScript Errors:"):
            return True
    return False

def condense_error(result: str) -> str:
    lines = [l.strip() for l in result.split('\n') if l.strip()]
    if not lines:
        return "Attempt failed."
    if "Exit Code: " in result:
        summary = lines[0]
        if len(lines) > 1:
            summary += f" - {lines[-1][:100]}"
        return f"Attempt failed: {summary}"
    elif "Found " in result and "issues:" in result:
        return f"Attempt failed: {lines[0]}"
    return f"Attempt failed: {lines[0][:100]}"

class ThinkingOrchestrator:
    def __init__(self, 
                 ui_bridge: Optional[AeveUIBridge] = None,
                 ask_user_callback: Optional[Callable[[TradeOffMatrix], Awaitable[str]]] = None,
                 ask_user_string_callback: Optional[Callable[[str], Awaitable[str]]] = None,
                 config: ModelConfig = DEFAULT_CONFIG, 
                 allow_sub_agents: bool = True):
        """
        Initializes the Thinking Orchestrator.
        """
        if ui_bridge:
            self.ask_user_callback = ui_bridge.ask_user_callback
            self.ask_user_string_callback = ui_bridge.ask_user_string_callback
        else:
            self.ask_user_callback = ask_user_callback or self._default_terminal_ask
            self.ask_user_string_callback = ask_user_string_callback or self._default_terminal_ask_string
            
        self.config = config
        self.allow_sub_agents = allow_sub_agents
        self.mcp = MCPClientManager()
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.mcp.load_config(os.path.join(base_dir, "mcp_config.json"))
        
        # Phase 1: Institutional Knowledge
        self.project_rules = get_project_rules(base_dir)

    async def _default_terminal_ask(self, matrix: TradeOffMatrix) -> str:
        """Fallback CLI prompt if no UI callback is provided."""
        print("\n\n" + "="*50)
        print("🛑 HUMAN-IN-THE-LOOP PAUSE: AMBIGUOUS ARCHITECTURE")
        print("="*50)
        print("\n--- AEVE'S INTERNAL SCRATCHPAD (REASONING) ---")
        print(matrix.scratchpad)
        print("----------------------------------------------\n")
        print(f"Intent Deduction: {matrix.intent_deduction}")
        print(f"Problem: {matrix.problem_statement}\n")
        
        print("--- Options ---")
        for i, opt in enumerate(matrix.options):
            print(f"[{i+1}] {opt.title} (Risk: {opt.risk_level})")
            print(f"    Pros: {', '.join(opt.pros)}")
            print(f"    Cons: {', '.join(opt.cons)}")
            
        custom_idx = len(matrix.options) + 1
        print(f"[{custom_idx}] Custom Input (Override and type your own approach)")
        
        # Async run_in_executor to not block the main loop if this fallback is used in an async runtime
        import asyncio
        loop = asyncio.get_running_loop()
        choice = await loop.run_in_executor(None, input, f"\nSelect 1-{len(matrix.options)}, or type {custom_idx} to provide custom input: ")
        choice = choice.strip()
        
        if choice == str(custom_idx):
            custom = await loop.run_in_executor(None, input, "Enter your custom architectural approach: ")
            return custom
        
        try:
            idx = int(choice) - 1
            if 0 <= idx < len(matrix.options):
                return f"Selected Option {idx+1}: {matrix.options[idx].title}"
        except ValueError:
            pass
            
        return "Custom fallback chosen by user due to invalid input."

    async def _default_terminal_ask_string(self, question: str) -> str:
        """Fallback CLI prompt for flat string questions (like terminal permissions)."""
        print("\n\n" + "="*50)
        print("🛑 HUMAN-IN-THE-LOOP PAUSE")
        print("="*50)
        print(f"\n[Aeve asks]: {question}")
        import asyncio
        loop = asyncio.get_running_loop()
        choice = await loop.run_in_executor(None, input, "Your answer (Yes/No): ")
        return choice.strip()

    async def process_task(self, task: str, memory_context: str) -> ThinkingResult:
        """
        The STTC Thinking Loop + ReAct Tool Calling.
        1. Explores codebase via Tools (Research Phase).
        2. Generates the Trade-Off Matrix.
        3. Evaluates ambiguity.
        4. Pauses for HITL if needed.
        """
        logger.info("Starting Research Phase...")
        
        system_content = SYSTEM_PROMPT_THINKING + "\n\nYou are currently in the research phase. Use tools to gather context."
        if self.project_rules:
            system_content = self.project_rules + system_content
            
        messages = [
            {"role": "system", "content": system_content},
            {"role": "user", "content": f"TASK:\n{task}\n\nMEMORY CONTEXT:\n{memory_context}"}
        ]
        
        base_tools = [t for t in STATIC_TOOLS if self.allow_sub_agents or t["name"] != "agent"]
        available_tools = base_tools + self.mcp.get_dynamic_tools()
        
        # ReAct Loop
        error_tool_call_ids = set()
        error_streak = 0
        
        for step in range(10): # max 10 tool turns
            response = await litellm.acompletion(
                model=self.config.thinking_model,
                messages=messages,
                tools=available_tools
            )
            msg = response.choices[0].message
            # Filter out none values for litellm message dict
            msg_dict = {k: v for k, v in msg.model_dump().items() if v is not None}
            messages.append(msg_dict)
            
            if not msg.tool_calls:
                logger.info("Research complete. No more tools called.")
                break
                
            step_has_success = False
            for tool_call in msg.tool_calls:
                args = json.loads(tool_call.function.arguments)
                logger.info(f"Tool Called: {tool_call.function.name}")
                result = await execute_tool(tool_call.function.name, args, self.ask_user_string_callback, self.mcp)
                
                is_err = is_error_result(tool_call.function.name, result)
                if is_err:
                    error_tool_call_ids.add(tool_call.id)
                    
                    # Condense prior errors to prevent context window explosion
                    for m in messages:
                        if m.get("role") == "tool" and m.get("tool_call_id") in error_tool_call_ids:
                            prefix = "Execution failed with the following traceback. Analyze the failure and try again.\n\n"
                            if m.get("content", "").startswith(prefix):
                                orig_result = m["content"][len(prefix):]
                                m["content"] = condense_error(orig_result)
                                
                    formatted_result = f"Execution failed with the following traceback. Analyze the failure and try again.\n\n{result}"
                else:
                    step_has_success = True
                    formatted_result = result
                    
                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "name": tool_call.function.name,
                    "content": formatted_result
                })
                
            if not step_has_success:
                error_streak += 1
            else:
                error_streak = 0
                
            if error_streak >= 3:
                logger.warning("Error streak reached 3. Breaking ReAct loop to prevent infinite error loop.")
                break
        else:
            logger.warning("ReAct loop reached maximum steps (10) without completing research. Proceeding with incomplete context.")
        
        logger.info("Moving to Trade-Off generation...")
        # Swap the system prompt to enforce the TradeOff formatting rules
        messages[0] = {"role": "system", "content": SYSTEM_PROMPT_TRADEOFF}
        
        matrix = await generate_tradeoff_matrix(messages, config=self.config)
        
        if matrix.is_ambiguous:
            logger.warning("Trade-Off Matrix is ambiguous. Triggering HITL interrupt()...")
            # 4-Option Architecture hook
            user_decision = await self.ask_user_callback(matrix)
            logger.info(f"User provided HITL input: {user_decision}")
            return ThinkingResult(decision_summary=user_decision, matrix=matrix, chosen_option_index=None, messages=messages)
        else:
            if 0 <= matrix.recommended_option_index < len(matrix.options):
                best_opt = matrix.options[matrix.recommended_option_index]
                summary = f"Selected Option {matrix.recommended_option_index + 1}: {best_opt.title}"
                logger.info(f"Matrix is clear. Proceeding autonomously with Option {matrix.recommended_option_index + 1}: {best_opt.title}")
                return ThinkingResult(decision_summary=summary, matrix=matrix, chosen_option_index=matrix.recommended_option_index, messages=messages)
            else:
                logger.warning("Matrix claims unambiguous but has invalid index. Defaulting to HITL.")
                user_decision = await self.ask_user_callback(matrix)
                return ThinkingResult(decision_summary=user_decision, matrix=matrix, chosen_option_index=None, messages=messages)
