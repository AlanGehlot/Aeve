import json
import asyncio
import os
from typing import Callable, Dict, List, Optional, Awaitable
from memory.logger import get_logger
from config import ModelConfig, DEFAULT_CONFIG
from thinking.tools import STATIC_TOOLS


def Question_render(payload):
    """Render a typed question for a plain-string UI callback."""
    lines = [payload.get('question', '')]
    if payload.get('context'):
        lines.append(payload['context'])
    for i, opt in enumerate(payload.get('options') or [], 1):
        mark = '  (recommended)' if opt == payload.get('recommended') else ''
        lines.append(f'  {i}. {opt}{mark}')
    return '\n'.join(lines)
from thinking.tool_schema import (select as select_tools, describe_selection,
                                  load_tools, for_provider, capabilities,
                                  PARALLEL_SAFE_TOOLS, initial_tool_choice)
from thinking.budget import RunBudget, CancelToken, Cancelled, BudgetExceeded
from thinking.executor import execute_tool
from thinking.mcp_client import MCPClientManager
from thinking import mcp_defer
from thinking.prompt_engine import PromptEngine
from ui_types import AeveUIBridge
from memory.ui_stream import stream_logger
from thinking.orchestrator import (append_active_set, is_error_result, condense_error,
                                   sanitize_tool_calls, _last_assistant_text,
                                   clean_final_answer,
                                   _MARKER_LINE_RE as _COMPLETE_RE,
                                   RESEARCH_BUDGET, RESEARCH_ERRORS,
                                   RESEARCH_MAX_STEPS,
                                   _BUG_TASK_RE, _tool_name)

logger = get_logger(__name__)

#: Tools kept in EXECUTION for a bug task.
#:
#: This used to be exactly {invoke_subagent, aeve_blackboard, send_message} --
#: every read and edit tool stripped, so the model's ONLY legal move was to
#: spawn a DAG. The observed cost of that cage (run 29437be8, "CI status icons
#: are backwards" -- one file, one inverted conditional):
#:
#:   11:54:14  bug task: execution restricted to DAG-only (26 -> 3)
#:   11:54:16  dispatcher refused 'aeve_skeleton'
#:   11:54:16  dispatcher refused 'ripgrep'
#:   ... 8m57s, 59 execution calls, 5m49s inside invoke_subagent, ONE aeve_edit
#:
#: `find_bug` -- the tool built for exactly this -- was itself banned from bug
#: tasks. A single-file bug cannot be expressed as a >=2-worker map-reduce, so
#: the cheap path was unreachable by construction.
#:
#: The DAG is still the right answer for a bug spanning several suspects, and
#: subagents genuinely do save tokens (a worker carries its own slice instead of
#: the parent's whole transcript). So it stays FIRST in the prompt -- but as the
#: recommended route, not the only one. The investigation and fix tools are back;
#: the model picks the shape that matches the bug.
_BUG_EXEC_KEEP = {
    # Orchestration -- still the preferred route for a multi-suspect bug.
    "invoke_subagent", "aeve_blackboard", "send_message",
    # Locate. Banning `find_bug` on bug tasks was the sharpest edge here.
    "find_bug", "find_symbol", "aeve_read", "ripgrep", "glob", "ls", "read",
    # Fix + prove. A one-line inversion needs one edit, not a worker pool.
    "aeve_edit", "multi_edit", "patch", "check_syntax", "verify_wiring",
}


def _restrict_to_dag(tools, task):
    """Narrow EXECUTION to the tools a bug task can actually use.

    Not a cage any more: the set above keeps locate/fix/verify alongside the DAG
    tools. What it still removes is the greenfield file-creation surface
    (`aeve_write`, `write_file`, `aeve_flow`), because a REPAIR that rewrites
    whole files is the failure this restriction was originally reaching for.
    """
    from thinking.executor import set_allowed_tools
    if not _BUG_TASK_RE.search(task or ""):
        set_allowed_tools(None)
        return tools
    names = {_tool_name(t) for t in tools}
    if "invoke_subagent" not in names:
        # Expected inside a subagent (they run with allow_sub_agents=False), so
        # this is debug, not a warning -- it fired 5x per run as pure noise.
        # The bug-task narrowing still applies; it just has no DAG tools to keep.
        logger.debug("bug task: no invoke_subagent in this phase (subagent "
                     "worker); keeping the locate/fix tools.")
    keep = {n for n in _BUG_EXEC_KEEP if n in names}
    out = [t for t in tools if _tool_name(t) in keep]
    if not out:
        # Never hand the model an empty toolbox. A restriction that removes
        # everything is worse than no restriction.
        logger.warning("bug task: restriction would leave 0 tools; lifting it.")
        set_allowed_tools(None)
        return tools
    set_allowed_tools(keep)
    logger.info("bug task: execution narrowed (%d -> %d): %s",
                len(tools), len(out), sorted(_tool_name(t) for t in out))
    return out

#: How an unfinished EXECUTION run explains itself. Deliberately separate from
#: the research-phase wording: execution may have left half-finished edits on
#: disk, which is the part the user has to act on.
_EXEC_INCOMPLETE = {
    RESEARCH_MAX_STEPS: ("⚠ Execution stopped at the step limit before "
                         "finishing the task."),
    RESEARCH_ERRORS: ("⚠ Execution stopped after repeated tool failures, so the "
                      "task is not finished."),
    RESEARCH_BUDGET: ("⚠ Execution stopped at its budget ceiling (cost, time or "
                      "a Stop) before finishing the task."),
}


#: The only tools a lean sub-agent (dumb executor) needs: write/edit files, the
#: blackboard, read, a shell, and a syntax check. Dropping the ~15 research /
#: navigation tools (find_symbol, ripgrep, aeve_skeleton, invoke_subagent, the
#: MCP tools, ...) from a worker's advertised set is pure token savings -- their
#: JSON schemas were roughly HALF the fixed per-step context, and a dumb executor
#: never calls them.
_LEAN_TOOL_NAMES = {
    "aeve_write", "aeve_edit", "write_file", "multi_edit", "patch",
    "aeve_read", "read", "aeve_blackboard", "bash", "check_syntax",
    "ls", "aeve_check_changes",
}


def _tool_name(t):
    if isinstance(t, dict):
        fn = t.get("function")
        if isinstance(fn, dict):
            return fn.get("name")
        return t.get("name")
    return None


def _lean_tool_subset(tools):
    """Keep only the write/read/blackboard/shell tools a dumb executor uses."""
    if not tools:
        return tools
    kept = [t for t in tools if _tool_name(t) in _LEAN_TOOL_NAMES]
    return kept or tools          # never strip to empty


class OutputOrchestrator:
    def __init__(self, 
                 ui_bridge: Optional[AeveUIBridge] = None,
                 ask_user_string_callback: Optional[Callable[[str], Awaitable[str]]] = None,
                 config: ModelConfig = DEFAULT_CONFIG, 
                 allow_sub_agents: bool = True,
                 budget=None,
                 cancel=None):
        
        self.ask_user_string_callback = ui_bridge.ask_user_string_callback if ui_bridge else ask_user_string_callback
        self.config = config
        self.allow_sub_agents = allow_sub_agents
        self.mcp = MCPClientManager()
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        # mcp_config.json is Aeve's own config (install dir, correct). Project
        # rules belong to the user's repo and are read per-request below.
        self.mcp.load_config(os.path.join(base_dir, "mcp_config.json"))
        # Optional run accounting and a way to stop mid-flight.
        # A shared RunBudget lets both phases bill into one total.
        self.budget = budget
        self.cancel = cancel

    @property
    def project_rules(self) -> str:
        """Rules for the CURRENT project, read fresh from the bound workspace.
        See ThinkingOrchestrator.project_rules for why this is not cached."""
        try:
            from thinking.executor import workspace_root
            from thinking.rules_parser import get_project_rules
            return get_project_rules(workspace_root())
        except Exception:
            return ""

    async def _verify_edits(self, rounds_done: int) -> str:
        """
        Syntax/compile-check every file this task edited.

        Returns feedback text when something is broken and the agent should keep
        working, or "" when the run may finish.

        Bounded on purpose. A check that can block completion forever is worse
        than no check: a missing compiler, or a genuinely unfixable environment
        problem, would strand every run. After `verify_max_retries` rounds the
        result is reported and the run is allowed to end — the user still sees
        the failure in the timeline, which is the point.
        """
        cfg = self.config
        # `verify` is the MASTER switch and governs both loops. It used to
        # govern only the outer one in core.py, so `behaviour.verify: "off"`
        # switched off the loop the user could see and left this one running —
        # one documented behaviour, two independent switches, and the setting
        # was not even loaded from settings.json until settings_schema existed.
        if str(getattr(cfg, "verify", "auto")).strip().lower() == "off":
            return ""
        if not getattr(cfg, "verify_edits", True):
            return ""
        if rounds_done >= getattr(cfg, "verify_max_retries", 2):
            logger.info("Verification retry budget spent; accepting the result.")
            return ""
        try:
            from thinking.executor import touched_files
            from thinking.verify import verify_files, format_report, summarise
            paths = touched_files()
            if not paths:
                return ""
            loop = asyncio.get_running_loop()
            from thinking.executor import workspace_root
            ws_root = workspace_root()
            results = await loop.run_in_executor(None, verify_files, paths, ws_root)
        except Exception as e:
            logger.warning(f"Edit verification skipped: {e}")
            return ""

        summary = summarise(results)
        logger.info(f"Verified {len(results)} edited file(s): {summary}")
        try:
            stream_logger.log_phase("verify", "end", 0.0, summary)
        except Exception:
            pass

        report = format_report(results)
        if not report:
            return ""
        return (report + "\n\nFix these files, then output "
                "'# Execution Complete' again. If a failure is caused by a "
                "missing tool or library rather than the code, say so plainly "
                "instead of editing further.")

    async def process_execution(self, task: str, decision_summary: str,
                                history: Optional[List[Dict[str, str]]] = None,
                                memory_context: str = "",
                                direct: bool = False,
                                lean: bool = False,
                                resume_messages: Optional[list] = None) -> str:
        # `lean` is the DUMB-EXECUTOR mode used by subagents. The Architect has
        # already researched and handed the subagent a fully detailed instruction,
        # so the worker must NOT re-explore: no repo map, no grounding block, a
        # tight step cap. Its whole context is its instruction + the blackboard.
        # This is the context-isolation win -- the expensive thinking happened
        # once in the Architect; the workers are cheap and carry only their slice.
        if resume_messages:
            self.messages = messages = resume_messages
        else:
            logger.info("Starting Output Execution Phase..."
                        + (" (lean sub-agent)" if lean else
                           " (direct mode, no research handoff)" if direct else ""))

            system_content = PromptEngine.build_output_prompt(self.project_rules,
                                                          direct=direct,
                                                          allow_sub_agents=self.allow_sub_agents)
            self.messages = messages = [{"role": "system", "content": system_content}]
            # `history` carries the conversation so far, so "add typing to it too"
            # resolves. Unlike research, execution only runs once the user has
            # approved the tradeoff matrix, so history is always populated here.
            # The user's intended architecture: DO NOT send the raw history
            # to the Main LLM. Rely on the Expanded Prompt + Memory Context instead.
            # In the two-phase flow the research loop already saw the memory
            # context and distilled it into the decision. In direct mode nothing
            # upstream has seen it, so it rides with the task - otherwise skipping
            # research would also silently skip everything Aeve remembers.
            # In direct mode there was no research phase to build a map of the repo,
            # so execution otherwise globs `**/*` and reads whole files just to find
            # where things live. Give it the same PageRank symbol map the research
            # phase gets, so it can jump straight to the right file with find_symbol
            # / aeve_read instead. Best-effort, and empty on a greenfield build
            # (nothing to map yet) — so it costs nothing there.
            repo_map = ""
            relevant = ""
            if direct and not lean:
                try:
                    from aeve_graph.repomap import repo_map_for
                    from thinking.executor import workspace_root, relevant_code_for
                    loop = asyncio.get_running_loop()
                    ws_root = workspace_root()
                    repo_map = await loop.run_in_executor(
                        None, repo_map_for, ws_root, 1200)
                    # Run the local semantic index ON THE TASK automatically, so the
                    # relevant symbols' bodies are in front of the model and it does
                    # not page through whole files to find them.
                    relevant = "" # bypassed relevant_code_for
                except Exception as e:
                    logger.warning(f"repo map / relevant-code skipped: {e}")

            user_content = f"ORIGINAL TASK:\n{task}\n\n"
            if relevant:
                user_content = (
                    "RELEVANT CODE — the local semantic index matched these symbols "
                    "to your request; their bodies are below. Start from these and "
                    "edit them directly; read the file only if you need more than "
                    f"what is shown:\n{relevant}\n\n" + user_content)
            if repo_map:
                user_content = (
                    "REPO MAP — the most-referenced symbols grouped by file, for orientation. "
                    "Use your tools dynamically based on what you need to find. "
                    "For example, use `ripgrep` to instantly find plain-text words across the codebase, "
                    "use `find_symbol` to locate specific class/function definitions, and use `aeve_read` to read files. "
                    "NEVER use the basic `read` tool to paginate through code line-by-line (e.g. 1-300) — this is a waste of tokens. ALWAYS use `find_symbol` or `aeve_read` to instantly pull the exact function body you need. "
                    "Verify by reading the real code, and don't assume this map is exhaustive:\n"
                    f"{repo_map}\n\n" + user_content)
            if memory_context and memory_context != "No previous context available.":
                user_content += f"MEMORY CONTEXT:\n{memory_context}\n\n"
            user_content += f"ARCHITECTURAL DECISION TO IMPLEMENT:\n{decision_summary}"
            messages.append({"role": "user", "content": user_content})
            # Same grounding block the research phase gets, same placement rule.
            # Skipped for a lean sub-agent: it works only from its own instruction,
            # not the session's active-set of touched files (context isolation).
            if not lean:
                messages = append_active_set(messages, self.config)
        
        # Phase-scoped and format-normalised. Previously every tool was passed
        # in Anthropic shape to an OpenAI-shaped API, and the research phase was
        # handed `patch` and `aeve_edit` despite its prompt forbidding edits.
        # Definitions come from thinking/tools_json/*.json, are filtered by
        # phase, then reshaped for whichever provider this model belongs to -
        # OpenAI, Anthropic, Gemini and DeepSeek disagree on both the wire
        # format and which JSON Schema keywords they accept.
        #
        # MCP schemas are loaded on demand (thinking/mcp_defer.py). This is the
        # phase that actually gets them, and the phase with the most steps, so
        # it is where the per-step tax was largest.
        available_tools, tool_registry = mcp_defer.build_tools(
            self.mcp, self.config, phase="execution",
            allow_sub_agents=self.allow_sub_agents,
            model=self.config.thinking_model, static_fallback=STATIC_TOOLS)
        if lean:
            # A dumb executor gets only the write/read/blackboard/shell tools;
            # this halves the fixed tool-schema tax on every one of its steps.
            available_tools = _lean_tool_subset(available_tools)
        available_tools = _restrict_to_dag(available_tools, (task or '') + ' ' + (decision_summary or ''))   # FORCE DAG on bugs (decision_summary carries the symptom across a resume)
        _caps = capabilities(self.config.thinking_model)
        logger.info(f"execution phase tools: {describe_selection(available_tools)}")

        budget = self.budget or RunBudget(max_steps=50)
        cancel = self.cancel
        
        error_tool_call_ids = set()
        error_streak = 0
        idle_nudges = 0
        verify_rounds = 0
        # STALL BREAKER: count identical (tool, args, result) triples. A model
        # that reissues the SAME call and gets the SAME result is making no
        # progress (e.g. an unparseable `python -c "…"` rejected every time), and
        # the step-level error_streak misses it whenever a parallel call in the
        # same step happens to succeed. Legit polling (bash_output) is safe: its
        # result changes, so the triple differs.
        _stall_counts = {}
        _STALL_LIMIT = 3
        # max_steps is a per-phase cap.  The shared RunBudget normally starts
        # at the research default (20); inheriting that verbatim made an edit
        # run stop after the research-sized allowance despite execution being
        # intentionally allowed a longer tool loop.  Cost/time/token ceilings
        # remain shared and are still checked on every iteration.
        # A lean sub-agent is a dumb executor: write the file(s) its instruction
        # names, post its blackboard contract, self-verify, done. It has no repo
        # map to explore, so it should converge in a handful of steps -- a tight
        # cap stops a weak model from looping instead of finishing.
        max_steps = 12 if lean else max(budget.max_steps or 0, 50)

        step = 0
        # Overwritten by every early break; the default covers falling out of
        # the `while` normally, which means the step ceiling was reached.
        exit_reason = RESEARCH_MAX_STEPS
        while step < max_steps:
            step += 1
            # A tool the model just loaded via mcp_tool_search becomes callable
            # here. Rebuilt only when the activation set actually changed, so
            # the tools array — part of the cached prompt prefix — stays byte
            # identical on every other step.
            if tool_registry is not None and tool_registry.consume_dirty():
                available_tools, _ = mcp_defer.build_tools(
                    self.mcp, self.config, phase="execution",
                    allow_sub_agents=self.allow_sub_agents,
                    model=self.config.thinking_model,
                    static_fallback=STATIC_TOOLS, registry=tool_registry)
                available_tools = _restrict_to_dag(available_tools, (task or '') + ' ' + (decision_summary or ''))
            try:
                # Bound the history before it outgrows the window (fatal on a
                # local model). Elides old tool-result text, keeps pairing intact.
                from thinking import context_budget
                messages = context_budget.compact_messages(messages, self.config)
                from thinking.cache_manager import PromptCacheManager
                messages = PromptCacheManager.configure_messages_for_caching(messages, self.config.thinking_model)
                extra_headers = PromptCacheManager.extra_headers(self.config.thinking_model)
                
                # Same wrapper the research phase uses. Calling
                # litellm.acompletion directly here meant the execution phase —
                # the one that actually writes files, and the longest-running
                # phase in a run — was the only phase with no cross-model
                # fallback and no way to be stopped mid-reply: one rate-limited
                # provider aborted it after three retries even with three other
                # models configured, and Stop was not noticed until the whole
                # reply had been generated.
                from thinking.llm import acomplete
                response = await acomplete(
                    model=self.config.thinking_model,
                    messages=messages,
                    config=self.config,
                    budget=budget,
                    tools=available_tools,
                    # An execution phase exists to change or verify the real
                    # workspace.  Do not let a model substitute an essay for
                    # that first concrete action.
                    tool_choice=(initial_tool_choice(self.config.thinking_model)
                                 if step == 1 and available_tools else "auto"),
                    extra_headers=extra_headers if extra_headers else None,
                    stream=getattr(self.config, "streaming", True),
                    cancel=cancel,
                    phase="execution",
                )
            except (Cancelled, BudgetExceeded) as stop:
                # A Stop landing mid-generation is the user's decision, not an
                # API error: it must not be retried, and it must not count
                # toward the error streak.
                logger.warning(f"Stopping execution phase: {stop}")
                exit_reason = RESEARCH_BUDGET
                break
            except Exception as e:
                logger.error(f"LLM API Exception: {e}")
                try:
                    from memory.runlog import runlog
                    runlog.llm_error("execution", str(e), attempt=error_streak + 1)
                except Exception:
                    pass
                error_streak += 1
                if error_streak >= 3:
                    # Still report what landed on disk — three failed API calls
                    # say nothing about the edits the first ten steps made.
                    return (f"{self._incomplete_summary(messages, RESEARCH_ERRORS)}"
                            f"\n\nLast API error: {str(e)[:200]}")
                messages.append({"role": "user", "content": f"System Alert: API error: {str(e)[:200]}. Retry."})
                await asyncio.sleep(2)
                continue
                
            # acomplete already billed this against the model that ACTUALLY
            # served it (budget= above), so cost follows a provider fallback
            # instead of always being attributed to thinking_model.
            try:
                budget.check(cancel)
            except (Cancelled, BudgetExceeded) as stop:
                logger.warning(f"Stopping execution phase: {stop}")
                exit_reason = RESEARCH_BUDGET
                break

            msg = response.choices[0].message
            if msg.content:
                if _COMPLETE_RE.search(msg.content):
                    # Before accepting "done", check that what was edited
                    # actually parses. The model declaring success is not
                    # evidence: a real run wrote 14KB of C++, said it was
                    # finished, and only discovered the toolchain problem
                    # afterwards. A lean sub-agent SKIPS this -- it is a dumb
                    # executor and the orchestrator verifies the whole DAG's
                    # output once at the end, so per-worker self-verify loops were
                    # just multiplying the same check (the "verified 8 times" case).
                    problems = "" if lean else await self._verify_edits(verify_rounds)
                    if problems:
                        verify_rounds += 1
                        messages.append({"role": "user", "content": problems})
                        continue
                    # Do NOT stream this one as a thought. It is the final
                    # answer and is about to be returned as the assistant
                    # message, so logging it here rendered the identical text
                    # twice - once inside a "Thought" block and once as the
                    # reply underneath it.
                    logger.info("Execution phase completed successfully.")
                    # strip the '# Execution Complete' marker / scratchpad so it
                    # doesn't leak into the user-facing reply (mirrors research phase).
                    return clean_final_answer(msg.content)
                stream_logger.log_thought(msg.content)


            msg_dict = {k: v for k, v in msg.model_dump().items() if v is not None}
            if "content" not in msg_dict:
                msg_dict["content"] = ""
            messages.append(sanitize_tool_calls(msg_dict))
            
            if not msg.tool_calls:
                # The model stopped calling tools without emitting the marker.
                # Nagging used to `continue` without incrementing anything, so a
                # model that considered itself finished but would not say the
                # magic words burned the full remaining step budget at full
                # context. Three nudges, then take what it produced.
                idle_nudges += 1
                if idle_nudges >= 3:
                    logger.warning("Model finished without the completion marker "
                                   "after 3 nudges; accepting its last message.")
                    return (clean_final_answer(msg.content)
                            or "Execution finished without a completion marker.")
                messages.append({"role": "user", "content":
                    "You stopped calling tools but did not output "
                    "'# Execution Complete'. If you are done, summarise and output "
                    "that marker. If not, continue using tools."})
                continue
                
            # Execute this turn's tool calls. Independent PURE-READ calls run
            # concurrently (the prompt already asks the model to batch related
            # reads); anything that writes, runs a shell, or asks the user stays
            # sequential. Results are recorded in the ORIGINAL call order so each
            # tool message still lines up with its tool_call_id.
            step_has_success = False
            slots = [None] * len(msg.tool_calls)     # (content, is_error) per call
            todo = []                                # (idx, tool_call, args) still to run

            for idx, tool_call in enumerate(msg.tool_calls):
                try:
                    args = json.loads(tool_call.function.arguments)
                except json.JSONDecodeError as e:
                    logger.error(f"Malformed JSON arguments in tool call {tool_call.function.name}: {e}")
                    slots[idx] = (f"Error: Malformed JSON arguments for tool "
                                  f"'{tool_call.function.name}': {e}. Please provide valid JSON arguments.", True)
                    continue
                # confirmation backstop for the edits the model should have asked
                # about but did not (interactive → kept serial). See clarify.py
                if tool_call.function.name in ("aeve_edit", "patch"):
                    blocked, guidance = False, ""
                    try:
                        from thinking.clarify import (edit_needs_confirmation,
                                                      signature_changed,
                                                      public_signature_question,
                                                      AskGate)
                        q = edit_needs_confirmation(
                            args.get("file") or args.get("file_path", ""),
                            args.get("search_block", ""),
                            args.get("replace_block", ""), task)
                        if q is None:
                            changed = signature_changed(args.get("search_block", ""),
                                                        args.get("replace_block", ""))
                            if changed:
                                q = public_signature_question(
                                    changed, args.get("file") or args.get("file_path", ""))
                        if q is not None and self.ask_user_string_callback:
                            gate = AskGate(lambda payload:
                                           self.ask_user_string_callback(
                                               Question_render(payload)))
                            gres = await gate.ask(q)
                            answer = str(gres.get("answer") or "").strip()
                            approved = (
                                gres["resolved"] and q.proceed_option is not None
                                and answer.lower() == q.proceed_option.lower())
                            if not approved:
                                blocked = True
                                guidance = gres["reason"] if not gres["resolved"] else (
                                    f"The user chose: \"{answer}\". Do not apply this "
                                    f"edit; follow that choice instead.")
                    except Exception as e:
                        logger.debug(f"clarify backstop skipped: {e}")
                    if blocked:
                        slots[idx] = (f"Edit not applied. {guidance}", True)
                        continue
                todo.append((idx, tool_call, args))

            def _classify(name, res, a):
                if is_error_result(name, res, a):
                    return (f"Execution failed. Analyze traceback:\n\n{res}", True)
                return (res, False)

            async def _run_one(tc, a):
                return await execute_tool(tc.function.name, a,
                                          self.ask_user_string_callback, self.mcp)

            _parallel_safe = PARALLEL_SAFE_TOOLS()    # registry-derived accessor
            par = [(i, tc, a) for (i, tc, a) in todo
                   if tc.function.name in _parallel_safe]
            seq = [(i, tc, a) for (i, tc, a) in todo
                   if tc.function.name not in _parallel_safe]
            if len(par) < 2:                         # nothing to gain forking one call
                seq, par = todo, []

            if par:
                gathered = await asyncio.gather(
                    *[_run_one(tc, a) for (_, tc, a) in par], return_exceptions=True)
                for (i, tc, a), res in zip(par, gathered):
                    slots[i] = ((f"Execution failed. Analyze traceback:\n\n{res}", True)
                                if isinstance(res, Exception)
                                else _classify(tc.function.name, res, a))
            for (i, tc, a) in seq:
                res = await _run_one(tc, a)
                slots[i] = _classify(tc.function.name, res, a)

            # record every result in the model's original call order
            for idx, tool_call in enumerate(msg.tool_calls):
                content, is_err = slots[idx] or ("Error: no result produced.", True)
                if is_err:
                    error_tool_call_ids.add(tool_call.id)
                else:
                    step_has_success = True

                # stall detection: same tool + same args + same result, repeated.
                try:
                    _args = getattr(tool_call.function, "arguments", "") or ""
                    _sig = (tool_call.function.name, _args,
                            (content if isinstance(content, str) else str(content))[:600])
                    _stall_counts[_sig] = _stall_counts.get(_sig, 0) + 1
                except Exception:
                    pass
                    
                if isinstance(content, str):
                    # best-effort, exactly like the research loop: a vision/workspace
                    # hiccup must NOT abort execution and lose the edit report.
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

            if error_streak >= 3:
                exit_reason = RESEARCH_ERRORS
                return self._incomplete_summary(messages, exit_reason)

            # Break a no-progress retry loop: the SAME call yielding the SAME
            # result N times means the model is stuck (a malformed command it
            # keeps reissuing), so stop instead of grinding until the user cancels.
            if any(c >= _STALL_LIMIT for c in _stall_counts.values()):
                logger.info(
                    "Execution stopped: a tool call repeated with no progress "
                    f"(same call + same result {_STALL_LIMIT}x) — breaking the loop.")
                exit_reason = RESEARCH_ERRORS
                return self._incomplete_summary(messages, exit_reason)

        return self._incomplete_summary(messages, exit_reason)

    def _incomplete_summary(self, messages, exit_reason: str) -> str:
        """What to say when execution stopped before declaring itself done.

        The old code returned the bare string "Execution timed out (reached max
        steps)" for EVERY early exit — including a budget ceiling and a user
        Stop, which are neither timeouts nor step limits. It also threw away the
        run: files had been edited and the reply mentioned none of them, so the
        only way to find out what changed was to look at the disk.

        Everything here is derived from state we already have, so it costs
        nothing and cannot fail on an exhausted budget.
        """
        parts = [_EXEC_INCOMPLETE.get(
            exit_reason, "⚠ Execution stopped before it finished.")]

        try:
            from thinking.executor import touched_files
            touched = list(touched_files() or [])
        except Exception:
            touched = []
        if touched:
            shown = ", ".join(os.path.basename(p) for p in touched[:8])
            more = f" (+{len(touched) - 8} more)" if len(touched) > 8 else ""
            parts.append(f"Files already changed: {shown}{more}. These edits are "
                         f"on disk — review them, or use /undo or the checkpoint "
                         f"list to roll them back.")
        else:
            parts.append("Nothing was written to disk.")

        progress = _last_assistant_text(messages)
        if progress:
            parts.append(f"Last thing it reported:\n{progress[:600]}")

        return "\n\n".join(parts)
