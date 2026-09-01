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
import re
import litellm
import asyncio
from thinking.tools import STATIC_TOOLS
from thinking.executor import execute_tool
from thinking.mcp_client import MCPClientManager
from thinking.prompt_engine import PromptEngine
from thinking.prompts import SYSTEM_PROMPT_TRADEOFF, SYSTEM_PROMPT_THINKING
from thinking.rules_parser import get_project_rules
from thinking.tool_schema import (select as select_tools, describe_selection,
                                  load_tools, for_provider, capabilities,
                                  PARALLEL_SAFE_TOOLS)
from thinking.budget import RunBudget, CancelToken, Cancelled, BudgetExceeded
from memory.ui_stream import stream_logger
from ui_types import AeveUIBridge
import os
import time
from contextlib import nullcontext as _nullctx


# --------------------------------------------------------------------------- #
# Why a ReAct phase stopped before it declared itself done.
#
# Shared by both orchestrators -- the execution phase (output_orchestrator)
# imports these to explain an unfinished run in words the user can act on:
# "stopped at the step limit" reads differently from "stopped at its budget
# ceiling", and collapsing them to one message loses the distinction the user
# needs to decide what to do next. The values are opaque sentinels; only their
# distinctness matters.
# --------------------------------------------------------------------------- #
RESEARCH_MAX_STEPS = "max_steps"
RESEARCH_ERRORS = "error_streak"
RESEARCH_BUDGET = "budget"

#: Step at which research gets a one-time nudge to converge -- commit to its
#: findings rather than keep browsing.
_RESEARCH_SOFT_CAP = 12

#: FORCED ORCHESTRATOR-ONLY for bug tasks. When the task reads as a runtime-bug
#: report, the research phase must NOT let the model self-diagnose -- we physically
#: strip the investigation tools so it can only plan the subagent DAG. (Prompt
#: directives alone don't hold with weaker models; this is the deterministic force.)
import re as _re
_BUG_TASK_RE = _re.compile(
    r"\b(wrong|incorrect|broken|bug|error|crash(?:es|ing)?|fail(?:s|ing|ed)?|"
    r"instead|should|never|always|stuck|stale|swap(?:ped)?|revers|backwards?|"
    r"invert(?:ed)?|negative|off[- ]by|doesn'?t|does not|not work|misbehav|"
    r"identical|duplicat|too (?:high|low|big|small|cold|hot|slow|fast|many|few))\b",
    _re.I)
#: Tools the orchestrator may NOT use itself on a bug task (subagents use them).
_ORCH_STRIP_TOOLS = {"ripgrep", "grep", "find_symbol", "aeve_read", "read",
                     "ls", "glob", "find_bug", "aeve_prune", "notebook_read",
                     "bash", "bash_background", "bash_output", "bash_kill"}

def _tool_name(t):
    if isinstance(t, dict):
        return t.get("name") or (t.get("function") or {}).get("name") or ""
    return getattr(t, "name", "") or ""


def _is_dedup_note(content: Any) -> bool:
    """True for an executor dedup pointer -- a result that starts "(You already ..."."""
    return isinstance(content, str) and content.lstrip().startswith("(You already ")


def append_active_set(messages: List[Dict[str, Any]],
                      config: ModelConfig = DEFAULT_CONFIG
                      ) -> List[Dict[str, Any]]:
    """
    Append the active-set grounding block as the FINAL message of a phase.

    The block is a small, recency-ranked list of what this session has touched,
    so the model can resolve "it", "that file", "the timelog" instead of asking
    every time (see thinking/active_set.py). It is appended once, at the end,
    before the ReAct loop starts.

    Best-effort by construction: grounding is an aid and must never fail a run.
    """
    try:
        if not getattr(config, "active_set", True):
            return messages
        from thinking import active_set
        b = active_set.bound()
        cid = b[0] if b else "default"
        turn = b[1] if b else 0
        block = active_set.render_block(
            cid, turn,
            max_entries=getattr(config, "active_set_max", active_set.MAX_ENTRIES),
            window=getattr(config, "active_set_window", active_set.WINDOW))
        if block:
            messages = list(messages) + [{"role": "user", "content": block}]
    except Exception as e:
        logger.debug(f"active-set grounding skipped: {e}")
    return messages


def sanitize_tool_calls(msg_dict: Dict[str, Any]) -> Dict[str, Any]:
    """
    Repair unparseable tool-call arguments BEFORE the message enters history.

    When a model hits its output limit mid-JSON, the truncated string comes
    back as `function.arguments`. Replacing with "{}" keeps the tool_call/result
    pairing intact while making the history valid again.
    """
    for tc in (msg_dict.get("tool_calls") or []):
        fn = tc.get("function") if isinstance(tc, dict) else None
        if not isinstance(fn, dict):
            continue
        args = fn.get("arguments")
        if isinstance(args, str):
            try:
                json.loads(args)
            except (ValueError, TypeError):
                logger.warning(
                    f"Tool call {fn.get('name')!r} returned truncated/invalid "
                    f"JSON arguments ({len(args)} chars); replacing with {{}} "
                    f"so the conversation stays sendable.")
                fn["arguments"] = "{}"
    return msg_dict


#: per-tool-result cap for the trade-off call
_TRADEOFF_TOOL_CHARS = 1600


def _condense_tool_results(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """A copy of the transcript with long tool outputs shortened."""
    out = []
    for m in messages:
        content = m.get("content")
        if (m.get("role") == "tool" and isinstance(content, str)
                and len(content) > _TRADEOFF_TOOL_CHARS):
            head = content[: _TRADEOFF_TOOL_CHARS * 2 // 3]
            tail = content[-_TRADEOFF_TOOL_CHARS // 3:]
            m = dict(m)
            m["content"] = (f"{head}\n...[{len(content) - _TRADEOFF_TOOL_CHARS} "
                            f"chars trimmed for the trade-off step]...\n{tail}")
        out.append(m)
    return out


#: the model's private working notes
_SCRATCHPAD_RE = re.compile(r"<scratchpad>.*?(?:</scratchpad>|\Z)\s*",
                            re.DOTALL | re.IGNORECASE)
_MARKER_LINE_RE = re.compile(r"(?m)^\s*#\s*Execution Complete\s*$\n?")


def clean_final_answer(text: str) -> str:
    """Strip scratchpad blocks and the completion marker from a final reply."""
    if not text:
        return text
    out = _SCRATCHPAD_RE.sub("", text)
    out = _MARKER_LINE_RE.sub("", out)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out or text.strip()


def _last_assistant_text(messages: List[Dict[str, Any]],
                         allow_preamble: bool = False) -> str:
    """
    The model's most recent prose, for the read-only path that returns an
    answer instead of an architectural decision.
    """
    for msg in reversed(messages or []):
        if msg.get("role") == "assistant":
            content = msg.get("content")
            if isinstance(content, str) and content.strip():
                return clean_final_answer(content)
    return ""


#: Commands whose exit code is an ANSWER, not a malfunction.
_EXIT_CODE_IS_AN_ANSWER = {
    "grep", "egrep", "fgrep", "rg", "ag", "findstr", "find",
    "test", "[", "diff", "cmp", "which", "where", "command", "hash",
}

_EXIT_CODE_RE = re.compile(r"^Exit Code:\s*(-?\d+)")


def _segment_heads(command: str) -> List[str]:
    """The command word of each pipeline/`;`/&&/|| segment, basename'd."""
    heads = []
    for seg in re.split(r"\|\|?|&&|;|\n", command or ""):
        seg = seg.strip()
        while seg and seg[0] in "({":
            seg = seg[1:].lstrip()
        m = re.match(r"\S+", seg)
        if not m:
            continue
        head = m.group(0).rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        head = head[:-4] if head.lower().endswith(".exe") else head
        heads.append(head)
    return heads


def _bash_exit_is_failure(result: str, command: str = "") -> bool:
    """Whether a non-zero bash exit should count against the error streak."""
    first = (result or "").split("\n", 1)[0]
    m = _EXIT_CODE_RE.match(first)
    if not m:
        return False
    code = int(m.group(1))
    if code == 0:
        return False
    if code == 1:
        if any(h in _EXIT_CODE_IS_AN_ANSWER for h in _segment_heads(command)):
            return False
    return True


def is_error_result(tool_name: str, result: str, args: Optional[Dict] = None) -> bool:
    if (result.startswith("Error:") or
        result.startswith("Execution Error:") or
        result.startswith("TypeScript/JavaScript Errors:") or
        result.startswith("MCP Tool Error:") or
        result.startswith("MCP Execution Error:")):
        return True
    if tool_name == "bash":
        if result.startswith("Exit Code: "):
            return _bash_exit_is_failure(result, (args or {}).get("command", ""))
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
                 allow_sub_agents: bool = True,
                 budget=None,
                 cancel=None):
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
        # Inbox for receiving messages asynchronously (e.g. from send_message tool)
        self.inbox = asyncio.Queue()
        self.conversation_id = getattr(self.config, "conversation_id", None) or "default"
        self.mcp = MCPClientManager()
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        # mcp_config.json is Aeve's OWN config and correctly lives in the
        # install dir. Project rules are NOT: they belong to the user's repo.
        self.mcp.load_config(os.path.join(base_dir, "mcp_config.json"))
        # Optional run accounting and a way to stop mid-flight.
        # A shared RunBudget lets both phases bill into one total.
        self.budget = budget
        self.cancel = cancel

    @property
    def project_rules(self) -> str:
        """
        Rules for the CURRENT project, read fresh each access.

        This orchestrator is constructed once and reused for every request,
        which may target different projects. Caching the rules at __init__ (and
        from Aeve's install dir) meant every task got the install dir's rules,
        forever. workspace_root() is bound per-request by set_workspace().
        """
        try:
            from thinking.executor import workspace_root
            return get_project_rules(workspace_root())
        except Exception:
            return ""

    async def _default_terminal_ask(self, matrix: TradeOffMatrix) -> str:
        """Fallback CLI prompt if no UI callback is provided."""
        # In the GUI/server there is no interactive stdin, so input() below
        # blocks a thread-pool worker forever. When stdin is not a TTY, do not
        # block: pick the recommended option (or the first) and record why.
        import sys
        if not sys.stdin or not sys.stdin.isatty():
            idx = getattr(matrix, "recommended_option_index", -1)
            if isinstance(idx, int) and 0 <= idx < len(matrix.options):
                chosen = matrix.options[idx]
            elif matrix.options:
                chosen = matrix.options[0]
            else:
                return "No interactive input available; proceeding with best judgement."
            logger.warning("No TTY for HITL question; auto-selecting recommended "
                           f"option '{chosen.title}'.")
            return f"Auto-selected (no interactive UI): {chosen.title}"
        print("\n\n" + "="*50)
        print("\U0001f6d1 HUMAN-IN-THE-LOOP PAUSE: AMBIGUOUS ARCHITECTURE")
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
        # This is the APPROVAL path for dangerous operations. With no TTY
        # input() would hang a worker forever, so refuse instead.
        import sys
        if not sys.stdin or not sys.stdin.isatty():
            logger.warning(f"No TTY to approve '{question}'; denying by default.")
            return "no"
        print("\n\n" + "="*50)
        print("\U0001f6d1 HUMAN-IN-THE-LOOP PAUSE")
        print("="*50)
        print(f"\n[Aeve asks]: {question}")
        loop = asyncio.get_running_loop()
        choice = await loop.run_in_executor(None, input, "Your answer (Yes/No): ")
        return choice.strip()

    async def process_task(self, task: str, memory_context: str = "",
                           history: Optional[List[Dict[str, str]]] = None,
                           skip_tradeoff: bool = False,
                           is_question: bool = False,
                           resume_messages: Optional[List[Dict[str, Any]]] = None) -> ThinkingResult:
        """
        The STTC Thinking Loop + ReAct Tool Calling.
        """
        logger.info(f"Starting Thinking (Research) Phase for task: {task[:50]}...")

        _is_bug_task = bool(_BUG_TASK_RE.search(task or ""))
        if not _is_bug_task and resume_messages is not None:
            # A /resume rewrites the task to "continue", dropping the original
            # symptom -> the force would silently disengage. Re-detect from the
            # carried brain state / memory so a resumed bug stays forced.
            _blob = (memory_context or "") + " " + " ".join(
                str(m.get("content", "")) for m in (resume_messages or [])
                if isinstance(m, dict))
            _is_bug_task = bool(_BUG_TASK_RE.search(_blob))

        system_content = SYSTEM_PROMPT_THINKING + "\n\nYou are currently in the research phase. Use tools to gather context."
        try:
            system_content = PromptEngine.build_thinking_prompt(self.project_rules,
                                                                allow_sub_agents=self.allow_sub_agents)
        except Exception:
            if self.project_rules:
                system_content = self.project_rules + system_content

        if resume_messages is not None:
            # We are continuing a previous agent's brain state
            messages = list(resume_messages)
            if messages and messages[0].get("role") == "system":
                messages[0]["content"] = system_content
            messages.append({"role": "user", "content": f"[CONTINUATION INSTRUCTION]:\n{task}"})
        else:
            # Standard fresh startup
            messages = [{"role": "system", "content": system_content}]
            # The user's intended architecture: DO NOT send the raw history 
            # to the Main LLM. Rely on the Expanded Prompt + Memory Context instead.
            pass

            repo_map = ""
            relevant = ""
            try:
                from aeve_graph.repomap import repo_map_for
                from thinking.executor import workspace_root, relevant_code_for
                loop = asyncio.get_running_loop()
                repo_map = await loop.run_in_executor(
                    None, lambda: repo_map_for(workspace_root(), 1200))
                relevant = "" # bypassed relevant_code_for
            except Exception as e:
                logger.warning(f"repo map / relevant-code skipped: {e}")
            ctx = f"TASK:\n{task}\n\nMEMORY CONTEXT:\n{memory_context}"
            if relevant:
                ctx = ("RELEVANT CODE -- the local semantic index matched these symbols to your "
                       "request; their bodies are below. Start from these and edit them directly; "
                       "read the file only if you need more than what is shown here:\n"
                       f"{relevant}\n\n" + ctx)
            if repo_map:
                if _is_bug_task:
                    ctx = ("REPO MAP -- the most-referenced symbols grouped by file, for "
                           "orientation ONLY. You are the ORCHESTRATOR: you have NO "
                           "investigation tools this phase. Do NOT try to diagnose the bug "
                           "yourself. Using this map plus `aeve_skeleton` (at most once), "
                           "plan the subagent DAG -- the COLLECTOR workers (one per suspect "
                           "file, each runs find_bug/ripgrep/aeve_read itself and writes "
                           "evidence to a blackboard key) and ONE VERIFIER worker "
                           "(depends_on all collectors, reads their evidence, runs a batch "
                           "test) -- then output the FINDINGS DAG plan and stop:\n"
                           f"{repo_map}\n\n" + ctx)
                else:
                    ctx = ("REPO MAP -- the most-referenced symbols grouped by file, for orientation. "
                       "Use your tools dynamically based on what you need to find. "
                       "For example, use `ripgrep` to instantly find plain-text words across the codebase, "
                       "use `find_symbol` to locate specific class/function definitions, and use `aeve_read` to read files. "
                       "NEVER use the basic `read` tool to paginate through code line-by-line (e.g. 1-300) — this is a waste of tokens. ALWAYS use `find_symbol` or `aeve_read` to instantly pull the exact function body you need. "
                       "Verify by reading the actual code, and don't assume this map is "
                       f"exhaustive:\n{repo_map}\n\n" + ctx)
            messages.append({"role": "user", "content": ctx})

        messages = append_active_set(messages, self.config)

        # Phase-scoped and format-normalised tools
        _declared = load_tools() or list(STATIC_TOOLS)
        _selected = select_tools(_declared + list(self.mcp.get_dynamic_tools()),
                                 phase="research", allow_sub_agents=self.allow_sub_agents)
        from thinking.executor import set_allowed_tools
        if _is_bug_task:
            # DETERMINISTIC FORCE: remove the investigation tools so the model
            # CANNOT self-diagnose a bug -- it must plan the subagent DAG instead.
            before = len(_selected)
            _selected = [t for t in _selected
                         if _tool_name(t) not in _ORCH_STRIP_TOOLS]
            logger.info("bug task: stripped %d investigation tool(s) from research "
                        "(orchestrator-only). Remaining: %s",
                        before - len(_selected),
                        [_tool_name(t) for t in _selected])
            # ENFORCE at the dispatcher too: DeepSeek calls tools it was never
            # offered, and execute_tool runs any named tool -- the advertised list
            # alone does nothing. This allow-list is the real force.
            set_allowed_tools({_tool_name(t) for t in _selected})
        else:
            set_allowed_tools(None)
        available_tools = for_provider(_selected, self.config.thinking_model)
        _caps = capabilities(self.config.thinking_model)
        logger.info(f"research phase tools: {describe_selection(available_tools)}")

        budget = self.budget or RunBudget(max_steps=20)
        cancel = self.cancel
        
        # ReAct Loop
        error_tool_call_ids = set()
        error_streak = 0
        progress_metric = 0
        unproductive_streak = 0
        nudged = False
        max_steps = budget.max_steps or 20
        
        step = 0
        research_t0 = time.monotonic()
        try:
            from memory.ui_stream import stream_logger as _sl
            _sl.log_phase("research", "start")
        except Exception:
            pass
        while step < max_steps:
            step += 1
            try:
                # Process any messages received in the background inbox
                while not self.inbox.empty():
                    msg_item = self.inbox.get_nowait()
                    messages.append({"role": "user", "content": f"[Message from Parent Agent]: {msg_item}"})

                # Bound the history before it outgrows the window
                from thinking import context_budget
                messages = context_budget.compact_messages(messages, self.config)
                from thinking.cache_manager import PromptCacheManager
                messages = PromptCacheManager.configure_messages_for_caching(messages, self.config.thinking_model)
                extra_headers = PromptCacheManager.extra_headers(self.config.thinking_model)

                from thinking.llm import acomplete
                response = await acomplete(
                    model=self.config.thinking_model,
                    messages=messages,
                    config=self.config,
                    budget=budget,
                    tools=available_tools,
                    extra_headers=extra_headers if extra_headers else None,
                    stream=getattr(self.config, "streaming", True),
                    cancel=cancel,
                    phase="research",
                )
            except (Cancelled, BudgetExceeded) as stop:
                logger.warning(f"Stopping research phase: {stop}")
                break
            except Exception as e:
                logger.error(f"LLM API Exception: {e}")
                try:
                    from memory.runlog import runlog
                    runlog.llm_error("research", str(e), attempt=error_streak + 1)
                except Exception:
                    pass
                error_streak += 1
                if error_streak >= 3:
                    logger.warning("Error streak reached 3 after API failures. Breaking ReAct loop.")
                    break
                messages.append({"role": "user", "content": f"System Alert: The previous completion attempt failed with API error: {str(e)[:200]}. Please retry."})
                await asyncio.sleep(2)
                continue

            try:
                budget.check(cancel)
            except (Cancelled, BudgetExceeded) as stop:
                logger.warning(f"Stopping research phase: {stop}")
                break

            msg = response.choices[0].message
            if msg.content:
                stream_logger.log_thought(msg.content)

            # Filter out none values for litellm message dict
            msg_dict = {k: v for k, v in msg.model_dump().items() if v is not None}
            if "content" not in msg_dict:
                msg_dict["content"] = ""
            messages.append(sanitize_tool_calls(msg_dict))
            
            if not msg.tool_calls:
                logger.info("Research complete. No more tools called.")
                break
                
            ERR_PREFIX = "Execution failed with the following traceback. Analyze the failure and try again.\n\n"
            step_has_success = False
            step_has_new_info = False
            slots = [None] * len(msg.tool_calls)
            todo = []

            for idx, tool_call in enumerate(msg.tool_calls):
                try:
                    args = json.loads(tool_call.function.arguments)
                except json.JSONDecodeError as e:
                    logger.error(f"Malformed JSON arguments in tool call {tool_call.function.name}: {e}")
                    slots[idx] = (f"Error: Malformed JSON arguments for tool "
                                  f"'{tool_call.function.name}': {e}. Please provide valid JSON arguments.", True)
                    continue
                logger.info(f"Tool Called: {tool_call.function.name}")
                todo.append((idx, tool_call, args))

            def _fmt(name, res, a):
                if is_error_result(name, res, a):
                    return (f"{ERR_PREFIX}{res}", True)
                return (res, False)

            async def _run_one(tc, a):
                return await execute_tool(tc.function.name, a,
                                          self.ask_user_string_callback,
                                          self.mcp, read_only=True)

            _parallel_safe = PARALLEL_SAFE_TOOLS()
            par = [(i, tc, a) for (i, tc, a) in todo
                   if tc.function.name in _parallel_safe]
            seq = [(i, tc, a) for (i, tc, a) in todo
                   if tc.function.name not in _parallel_safe]
            if len(par) < 2:
                seq, par = todo, []

            if par:
                gathered = await asyncio.gather(
                    *[_run_one(tc, a) for (_, tc, a) in par], return_exceptions=True)
                for (i, tc, a), res in zip(par, gathered):
                    slots[i] = ((f"{ERR_PREFIX}{res}", True) if isinstance(res, Exception)
                                else _fmt(tc.function.name, res, a))
            for (i, tc, a) in seq:
                res = await _run_one(tc, a)
                slots[i] = _fmt(tc.function.name, res, a)

            for idx, tool_call in enumerate(msg.tool_calls):
                content, is_err = slots[idx] or ("Error: no result produced.", True)
                if is_err:
                    error_tool_call_ids.add(tool_call.id)
                    for m in messages:
                        if (m.get("role") == "tool"
                                and m.get("tool_call_id") in error_tool_call_ids
                                and m.get("content", "").startswith(ERR_PREFIX)):
                            m["content"] = condense_error(m["content"][len(ERR_PREFIX):])
                else:
                    step_has_success = True
                    if not _is_dedup_note(content):
                        step_has_new_info = True

                if isinstance(content, str):
                    try:
                        from thinking.vision import inject_vision
                        from thinking.executor import workspace_root
                        ws_root = workspace_root()
                        content = inject_vision(content, ws_root)
                    except Exception:
                        pass

                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "name": tool_call.function.name,
                    "content": content,
                })

            if not step_has_success:
                error_streak += 1
            else:
                error_streak = 0

            if step_has_new_info:
                progress_metric += 1
                unproductive_streak = 0
                if progress_metric > 6 and progress_metric % 4 == 0 and max_steps < 26:
                    max_steps += 3
            else:
                unproductive_streak += 1

            if unproductive_streak >= 2:
                logger.info("Research stopped surfacing new information; "
                            "converging early instead of re-treading it.")
                break

            if not nudged and step >= _RESEARCH_SOFT_CAP:
                nudged = True
                messages.append({"role": "user", "content":
                    "You have explored enough to name the change sites. Unless "
                    "you are missing something specific, stop calling tools now "
                    "and give your FINDINGS."})

            if error_streak >= 3:
                logger.warning("Error streak reached 3. Breaking ReAct loop to prevent infinite error loop.")
                break
        else:
            logger.warning(f"ReAct loop reached dynamic maximum steps ({max_steps}) without completing research. Proceeding with incomplete context.")

        _research_elapsed = time.monotonic() - research_t0
        budget.add_seconds("research", _research_elapsed)
        try:
            from memory.ui_stream import stream_logger as _sl
            _sl.log_phase("research", "end", _research_elapsed,
                          f"{step} step{'s' if step != 1 else ''}")
        except Exception:
            pass

        if skip_tradeoff:
            logger.info("Trade-off phase skipped (read-only question).")
            answer = _last_assistant_text(messages) or \
                "I looked into it but could not produce an answer."
            return ThinkingResult(decision_summary=answer, matrix=None,
                                  chosen_option_index=None, messages=messages)

        logger.info("Moving to Trade-Off generation...")
        # Swap the system prompt to enforce the TradeOff formatting rules
        try:
            messages[0] = {"role": "system", "content": PromptEngine.build_tradeoff_prompt(self.project_rules)}
        except Exception:
            messages[0] = {"role": "system", "content": SYSTEM_PROMPT_TRADEOFF}

        from thinking.cache_manager import PromptCacheManager
        messages = PromptCacheManager.configure_messages_for_caching(messages, self.config.thinking_model)

        matrix_messages = _condense_tool_results(messages)
        if matrix_messages and matrix_messages[-1].get("role") == "assistant":
            matrix_messages.append({
                "role": "user",
                "content": "Please review the research findings above and generate the Trade-Off Matrix."
            })
            
        with (budget.phase("tradeoff") if budget else _nullctx()):
            matrix = await generate_tradeoff_matrix(matrix_messages, config=self.config,
                                                    budget=self.budget)
        try:
            stream_logger.log_tradeoff(matrix.model_dump())
        except AttributeError:
            import dataclasses
            stream_logger.log_tradeoff(dataclasses.asdict(matrix))

        if matrix.is_ambiguous:
            logger.warning("Trade-Off Matrix is ambiguous. Triggering HITL interrupt()...")
            # 4-Option Architecture hook
            user_decision = await self.ask_user_callback(matrix)
            logger.info(f"User provided HITL input: {user_decision}")
            return ThinkingResult(decision_summary=user_decision, matrix=matrix, chosen_option_index=None, messages=messages)
        else:
            if getattr(matrix, 'is_architectural', True) is False:
                summary = "Straightforward implementation (no architectural tradeoffs needed)."
                logger.info("Task is not architectural. Proceeding autonomously.")
                return ThinkingResult(decision_summary=summary, matrix=matrix, chosen_option_index=None, messages=messages)
            elif 0 <= matrix.recommended_option_index < len(matrix.options):
                best_opt = matrix.options[matrix.recommended_option_index]
                summary = f"Selected Option {matrix.recommended_option_index + 1}: {best_opt.title}"
                logger.info(f"Matrix is clear. Proceeding autonomously with Option {matrix.recommended_option_index + 1}: {best_opt.title}")
                return ThinkingResult(decision_summary=summary, matrix=matrix, chosen_option_index=matrix.recommended_option_index, messages=messages)
            else:
                logger.warning("Matrix claims unambiguous but has invalid index. Defaulting to HITL.")
                user_decision = await self.ask_user_callback(matrix)
                return ThinkingResult(decision_summary=user_decision, matrix=matrix, chosen_option_index=None, messages=messages)
