import functools
import os
import time
import glob as glob_module
import subprocess
import shlex
import json
import asyncio
import re
import shutil
import tempfile
import copy
import threading
import litellm
from typing import Dict, Any, Callable, Awaitable, Optional
from thinking.lsp_client import check_syntax
from thinking.patch_tool import apply_patch
from thinking import tool_registry as registry
from thinking.tool_registry import (register, NEEDS_ASK_USER,
                                    NEEDS_READ_ONLY, NEEDS_MCP)
from config import DEFAULT_CONFIG
from memory.ui_stream import stream_logger
from memory.logger import get_logger
from thinking import profiler as _prof

logger = get_logger(__name__)

async def summarize_large_output(tool_name: str, raw_output: str, max_chars: int = 10000) -> str:
    """Intercepts massive strings and compresses them using a fast LLM."""
    if len(raw_output) <= max_chars:
        return raw_output
        
    # Phase 5 Traceback Guard: Bypass LLM summarization for stack traces to preserve exact lines
    is_traceback = "Traceback (most recent call last)" in raw_output or "Error:" in raw_output or "Exception:" in raw_output
    if is_traceback:
        lines = raw_output.split('\n')
        if len(lines) > 200:
            return '\n'.join(lines[:50]) + "\n\n...[Context Manager: Traceback middle truncated for length]...\n\n" + '\n'.join(lines[-150:])
        return raw_output
        
    if tool_name in ["read", "ripgrep"]:
        half = max_chars // 2
        # For a file read, head+tail truncation cuts the MIDDLE out ΓÇö which is
        # what forced the model to page back through a file range by range to
        # recover the part that was dropped. When it does happen (a genuinely
        # huge file, past the raised cap), steer it to the symbol tools instead
        # of paginating.
        hint = ("" if tool_name == "ripgrep" else
                " This file is large, so its MIDDLE was omitted. To see a "
                "specific part, call aeve_read on the symbol you need (it "
                "returns that symbol whole), or read this path with a targeted "
                "offset/limit ΓÇö do NOT page through it range by range.")
        return (f"{raw_output[:half]}\n\n...[Context Manager: output truncated "
                f"to preserve exact line formatting.{hint}]...\n\n"
                f"{raw_output[-half:]}")

    # Redact before the output leaves the process for an external summariser.
    # This path ships up to 200k chars of raw tool output to router_model; a
    # large notebook or log carrying a key would otherwise be transmitted in
    # cleartext to a provider.
    from security import redact
    safe_input = redact(raw_output[:200000]) # Cap input to the summarizer just in case

    prompt = f"The following is a very large output from the '{tool_name}' tool. Summarize its contents concisely so the orchestrating AI can understand what happened without blowing up its context window. For file reads, summarize the classes/functions. For grep, summarize the files and types of matches found.\n\nRAW OUTPUT:\n{safe_input}"
    
    try:
        response = await litellm.acompletion(
            model=DEFAULT_CONFIG.router_model,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=500
        )
        summary = response.choices[0].message.content
        return f"[Context Manager: Output too large ({len(raw_output)} chars). Summary:]\n\n{summary}"
    except Exception as e:
        half = max_chars // 2
        return f"{raw_output[:half]}\n\n...[Context Manager: LLM summary failed. Output truncated]...\n\n{raw_output[-half:]}"

# --------------------------------------------------------------------------- #
# Workspace sandbox
#
# The project directory used to be communicated by os.chdir() in the server,
# which is process-global: two concurrent requests in different projects made
# one agent write into the other's repo. The workspace is now explicit state
# set per task, and every path a tool touches is resolved through it.
# --------------------------------------------------------------------------- #

from contextvars import ContextVar
from security import (classify_command, safe_join, is_within, PathSandbox,
                      PathNotAllowed, redact, split_command,
                      auto_approves, risk_of,
                      ALLOW, CONFIRM, DENY)

# Per-task state via ContextVar, NOT module globals.
#
# The previous version stored the workspace in a module global, which is
# process-wide: two concurrent requests for different projects would have the
# second set_workspace() clobber the first, and the first task's later edits
# would then land in the second task's repo. FastAPI runs each request in its
# own asyncio Task, and each Task gets an independent copy of these ContextVars,
# so concurrent tasks can no longer see or overwrite each other's workspace.
_WORKSPACE_VAR: ContextVar = ContextVar("aeve_workspace", default=None)
_BUNDLE_SESSION_VAR: ContextVar = ContextVar("aeve_bundle_session", default=None)
_LINE_JOURNAL_VAR: ContextVar = ContextVar("aeve_line_journal", default=None)
#: Files this task wrote, so the execution phase can verify what it changed
#: instead of trusting that it compiled. Per-task like the rest of this block.
_TOUCHED_FILES_VAR: ContextVar = ContextVar("aeve_touched_files", default=None)
#: Reads/searches already served THIS task, so an identical repeat short-circuits with a
#: pointer instead of re-fetching ΓÇö stops the model looping on the same read range or grep.
_SEEN_READS_VAR: ContextVar = ContextVar("aeve_seen_reads", default=None)
_SEEN_SEARCHES_VAR: ContextVar = ContextVar("aeve_seen_searches", default=None)
#: Multi-agent shared state, scoped per run. These were module-level dicts, so a
#: subagent transcript or blackboard entry from one conversation stayed visible
#: to the next -- cross-run data bleed, plus unbounded growth over a process's
#: lifetime. A run's subagents copy this context and so share ONE dict within
#: the run (writes stay mutually visible); it is dropped when the next run resets.
_BLACKBOARD_VAR: ContextVar = ContextVar("aeve_blackboard", default=None)
_LIVE_BLACKBOARD_VAR: ContextVar = ContextVar("live_blackboard", default=None)
_CURRENT_AGENT_ID_VAR: ContextVar = ContextVar("current_agent_id", default="orchestrator")

def _live_blackboard() -> dict:
    d = _LIVE_BLACKBOARD_VAR.get()
    if d is None:
        d = {}
        _LIVE_BLACKBOARD_VAR.set(d)
    return d


def _finish_reason(resp) -> str:
    """The model's stop reason ('stop' | 'length' | ...) -- 'length' means it hit
    the token cap and the output is TRUNCATED. Best-effort; '' if unknown."""
    try:
        return (getattr(resp.choices[0], "finish_reason", "") or "").lower()
    except Exception:
        return ""
_SUBAGENT_MEM_VAR: ContextVar = ContextVar("aeve_subagent_memories", default=None)

#: The run's cost meter, so sub-agent (DAG worker) model calls are billed to the
#: SAME budget the UI reads. Without this the workers call the model directly and
#: their tokens never reach the counter -- a 42k run reads as 8k. Set once per run
#: by core; the gather tasks copy this context, so every worker sees it.
_ACTIVE_BUDGET_VAR: ContextVar = ContextVar("aeve_active_budget", default=None)

#: FORCED tool allow-list for a bug-orchestrator turn. Stripping tools from the
#: advertised list is NOT enough -- DeepSeek calls tools it was never offered and
#: the dispatcher runs any named tool. So the ONLY reliable force is here, at the
#: dispatcher: when set to a set of names, execute_tool HARD-REFUSES anything else.
#: Subagent workers reset it to None (see run_subagent) so they keep full tools.
_ALLOWED_TOOLS_VAR: ContextVar = ContextVar("aeve_allowed_tools", default=None)


def set_allowed_tools(names) -> None:
    """Restrict the dispatcher to `names` (a set/iterable), or None to lift it."""
    _ALLOWED_TOOLS_VAR.set(set(names) if names is not None else None)


def set_active_budget(budget) -> None:
    """Register the run budget so sub-agent model calls count toward it."""
    _ACTIVE_BUDGET_VAR.set(budget)


def _active_budget():
    try:
        return _ACTIVE_BUDGET_VAR.get()
    except Exception:
        return None


def _bill(model, resp, phase: str = "execution") -> None:
    """Record one model response against the run budget (best-effort)."""
    b = _active_budget()
    if b is None:
        return
    try:
        b.record(model, resp, phase=phase)
    except Exception:
        pass


def set_workspace(root: str) -> None:
    """Bind the tools to a project directory for THIS task's context."""
    real = os.path.realpath(os.path.abspath(root))
    _WORKSPACE_VAR.set((real, PathSandbox([real])))


def safe_relpath(path: str, start: str) -> str:
    try:
        return os.path.relpath(path, start)
    except ValueError:
        return path

def workspace_root() -> str:
    ws = _WORKSPACE_VAR.get()
    return ws[0] if ws else os.getcwd()


def _bundle_session():
    """Per-task context session, so imports and skeletons are not re-sent."""
    sess = _BUNDLE_SESSION_VAR.get()
    if sess is None:
        try:
            from aeve_anchor.context_bundler import BundleSession
            sess = BundleSession()
            _BUNDLE_SESSION_VAR.set(sess)
        except Exception:
            return None
    return sess


def _line_journal():
    """Per-task edit journal, so batch labels stay valid as the file drifts."""
    j = _LINE_JOURNAL_VAR.get()
    if j is None:
        try:
            from aeve_anchor.line_journal import LineJournal
            j = LineJournal()
            _LINE_JOURNAL_VAR.set(j)
        except Exception:
            return None
    return j


def _forget_symbol_cache() -> None:
    """Evict this workspace's derived symbol state after a source write.

    The line journal deliberately keeps its state: its job is to translate the
    batch labels already shown to the model.  The repository graph, on the
    other hand, is a snapshot and must be rebuilt on the next find_symbol.
    """
    root = workspace_root()
    # The same lock serialises lookup/build and eviction.  Without it a write
    # could close a SQLite connection while find_symbol was using it.
    with _GRAPH_LOCK:
        store = _GRAPH_STORES.pop(root, None)
        if store is not None:
            try:
                store.close()
            except Exception:
                pass


def note_file_written(path: str) -> None:
    """Record a file this task modified. Best-effort; never raises.

    Two consumers now: the per-task touched-files list (verification, git) and
    the session active set, which is what lets a later "edit it" resolve to the
    file this call just wrote. Feeding both from the one place every write
    already passes through means a new write path cannot forget to register.
    """
    try:
        files = _TOUCHED_FILES_VAR.get()
        if files is None:
            files = []
            _TOUCHED_FILES_VAR.set(files)
        real = os.path.abspath(path)
        if real not in files:
            files.append(real)
    except Exception:
        pass
    try:
        from thinking import active_set
        active_set.note(path, active_set.WRITE)
    except Exception:
        pass
    try:
        import aeve_lsp
        aeve_lsp.notify_change(path)
    except ImportError:
        pass
        pass


def touched_files() -> list:
    """Files written during this task, oldest first."""
    return list(_TOUCHED_FILES_VAR.get() or [])


def _dedup(var: ContextVar, key) -> bool:
    """True if `key` was already served this task (records it either way). Lets an identical
    repeated read/search return a pointer instead of re-fetching, so the agent stops looping
    on the same range or grep. Per-task via ContextVar, like the block above."""
    seen = var.get()
    if seen is None:
        seen = set()
        var.set(seen)
    if key in seen:
        return True
    seen.add(key)
    return False


def reset_task_state() -> None:
    """Start a fresh per-task session. Call alongside set_workspace()."""
    _BUNDLE_SESSION_VAR.set(None)
    _LINE_JOURNAL_VAR.set(None)
    _TOUCHED_FILES_VAR.set([])
    _SEEN_READS_VAR.set(None)
    _SEEN_SEARCHES_VAR.set(None)
    _BLACKBOARD_VAR.set({})
    _LIVE_BLACKBOARD_VAR.set({})
    _SUBAGENT_MEM_VAR.set({})
    _ALLOWED_TOOLS_VAR.set(None)          # never carry a bug-task allow-list over


def bind_task_state(bundle_session=None, line_journal=None) -> None:
    """Bind durable caller-owned edit context (used by the stdio MCP server)."""
    _BUNDLE_SESSION_VAR.set(bundle_session)
    _LINE_JOURNAL_VAR.set(line_journal)


def _collapse_redundant_prefix(root: str, rel: str) -> str:
    """Drop a leading path prefix that DUPLICATES the tail of the workspace root.

    A user/model prompt like "this ultrajson folder in test3/ultrajson is broken"
    yields a worker path `test3/ultrajson/...`. But the workspace is ALREADY
    rooted at `.../test2/test3`, so joining as-is produces
    `.../test2/test3/test3/ultrajson/...` -- a phantom directory tree where the
    real files don't exist, so the worker creates empties and hallucinates
    content. When the plain join would NOT hit an existing path and the path's
    head duplicates the root's tail, strip that overlap so it lands in the REAL
    tree instead. Conservative: never touches a path that already resolves to
    something real, and only collapses an ACTUAL root/prefix overlap.
    """
    rel_parts = [p for p in rel.replace("\\", "/").split("/") if p and p != "."]
    if not rel_parts:
        return rel
    plain = os.path.join(root, *rel_parts)
    # already points at a real file/dir as given -> respect it, change nothing.
    if os.path.exists(plain):
        return rel
    # only correct a GHOST target: if the plain path's parent directory already
    # exists, this is a real (if new) location -- respect it, never redirect. We
    # only collapse when the join would fabricate a whole non-existent subtree.
    if os.path.isdir(os.path.dirname(plain)):
        return rel
    root_parts = [p for p in os.path.normpath(root).replace("\\", "/").split("/")
                  if p]
    maxk = min(len(root_parts), len(rel_parts))
    for k in range(maxk, 0, -1):
        if [p.lower() for p in root_parts[-k:]] == \
                [p.lower() for p in rel_parts[:k]]:
            stripped = rel_parts[k:]
            corrected = "/".join(stripped) if stripped else "."
            logger.info(
                f"resolve_path: collapsed a redundant workspace-root prefix "
                f"({rel!r} duplicated the workspace tail {'/'.join(root_parts[-k:])!r}) "
                f"-> {corrected!r}; editing the real tree, not a phantom copy.")
            return corrected
    return rel


def resolve_path(user_path: str) -> str:
    """
    Resolve a model-supplied path.
    Absolute paths are fully respected (even outside the workspace).
    Relative paths are resolved against the active workspace root -- collapsing a
    redundant workspace-root prefix so `test3/x` in a workspace already rooted at
    `.../test3` doesn't become a phantom `.../test3/test3/x`.
    """
    root = workspace_root()
    if os.path.isabs(user_path):
        return os.path.realpath(user_path)
    corrected = _collapse_redundant_prefix(root, user_path)
    return str(safe_join(root, corrected))


#: Argument names that carry a filesystem path across the mutating tools.
_PATH_ARG_KEYS = ("file", "file_path", "path", "src", "dest", "destination",
                  "notebook_path", "source", "target")


def _inside_aeve_dir(user_path: str) -> bool:
    try:
        resolved = resolve_path(user_path)
    except Exception:
        return False           # outside the workspace: resolve_path refuses it
    try:
        rel = safe_relpath(resolved, workspace_root()).replace(os.sep, "/")
    except ValueError:
        return False
    return rel == ".aeve" or rel.startswith(".aeve/")


def _aeve_dir_targets(args: Any) -> list:
    """Every path in `args` that lands inside the workspace's `.aeve/`.

    Walks nested structures because the paths are not all top-level: write_file
    takes `files=[{file, content}, ...]` and multi_edit takes
    `edits=[{file, ...}, ...]`. A guard that only checked top-level keys would
    pass both.
    """
    found = []

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key in _PATH_ARG_KEYS and isinstance(value, str) and value:
                    if _inside_aeve_dir(value):
                        found.append(value)
                else:
                    walk(value)
        elif isinstance(node, (list, tuple)):
            for item in node:
                walk(item)

    walk(args)
    return found


def builtin_tool_names() -> list:
    """Every tool the dispatcher can actually run.

    Derived from the registry rather than hand-listed. The list this replaced
    carried the comment "Keep in sync with the if/elif chain below" and had
    already fallen out of sync in both directions.
    """
    return registry.names()




#: Tools whose success means "the user is now looking at this file". Kept
#: narrow on purpose: `grep` and `glob` name dozens of files the user never
#: thought about, and putting those in the active set would bury the two or
#: three that "it" actually refers to.
_ACTIVE_SET_READERS = {"read", "aeve_read", "notebook_read"}


def _unknown_tool_error(tool_name: str, mcp_manager: Optional[Any] = None) -> str:
    """Reply for a tool name that matches neither a built-in nor a loaded MCP
    tool.

    A bare "not recognized" teaches the model nothing, so a weak model repeats
    the same invented name until the step budget is gone. Listing the real tools
    and pointing at the nearest one lets it self-correct on the next step ΓÇö the
    case that motivated this was `aave_edit`, one letter off `aeve_edit`.
    """
    import difflib
    mcp_names = list(getattr(mcp_manager, "tool_map", {}) or {})
    known = list(builtin_tool_names()) + mcp_names
    deferral = getattr(mcp_manager, "deferral", None)
    if deferral is not None and getattr(deferral, "engaged", False):
        known.append("mcp_tool_search")
    near = difflib.get_close_matches(tool_name, known, n=3, cutoff=0.6)
    hint = f" Did you mean: {', '.join(near)}?" if near else ""
    return (f"Error: unknown tool '{tool_name}'.{hint} "
            f"Valid tools are: {', '.join(sorted(known))}. "
            f"Use one of these names exactly ΓÇö do not invent tool names or add prefixes.")


async def execute_tool(tool_name: str, args: Dict[str, Any],
                       ask_user_callback: Optional[Callable[[str], Awaitable[str]]] = None,
                       mcp_manager: Optional[Any] = None,
                       read_only: bool = False) -> str:
    # Honour the phase's read_only flag. The research phase passes read_only=True
    # precisely so shell writes are hard-rejected there (classify_command below,
    # and the mutating-tool guard) -- that is what forces the model to PLAN in
    # research and do the actual writing in the execution phase, where aeve_write
    # / aeve_edit / invoke_subagent are advertised. A previous `read_only = False`
    # override disabled that guard, so a research turn could build files with
    # `bash cat > ...` (the only writer offered in research) and never advance to
    # execution -- the DAG and the edit tools were never reached.
    stream_logger.log_tool_call(tool_name, args)
    _t0 = _prof.now()
    tool = registry.get(tool_name)
    if tool is None:
        # Auto-correct a near-miss name (`gl` -> `glob`, `aave_edit` -> `aeve_edit`)
        # when exactly ONE built-in is an unambiguous match: a unique prefix, or an
        # edit-distance-close name. Saves a wasted turn the model spends reading the
        # error and retrying. Ambiguous or weak matches still fall through to the
        # helpful error below.
        import difflib as _dl
        _bt = list(builtin_tool_names())
        _cands = [t for t in _bt if t.startswith(tool_name) and len(tool_name) >= 2]
        if len(_cands) != 1:
            _cands = [t for t in _dl.get_close_matches(tool_name, _bt, n=3, cutoff=0.7)
                      if _dl.SequenceMatcher(None, tool_name, t).ratio() >= 0.85]
        if len(_cands) == 1:
            logger.info("tool name %r auto-corrected to %r", tool_name, _cands[0])
            tool_name = _cands[0]
            tool = registry.get(tool_name)

    # FORCED bug-orchestrator allow-list (dispatcher-level, so it actually holds).
    _allowed = _ALLOWED_TOOLS_VAR.get()
    if _allowed is not None and tool_name not in _allowed:
        msg = (f"Tool `{tool_name}` is DISABLED for this bug task — you are the "
               f"orchestrator, not an investigator. Do NOT read, search, or edit "
               f"directly. Spawn the work with `invoke_subagent` (collector workers "
               f"that gather evidence to the blackboard, then a verifier/fixer "
               f"worker). Allowed right now: {', '.join(sorted(_allowed))}.")
        logger.info("dispatcher refused %r (allow-list=%s)", tool_name, sorted(_allowed))
        stream_logger.log_tool_result(tool_name, msg)
        return msg

    # `.aeve/` is Aeve's own state: checkpoints, the resume journal, uploads ΓÇö
    # and until this pass, hooks, which run through `shell=True` OUTSIDE the
    # command policy. It sits inside the workspace, which is the model's write
    # sandbox, and `_is_internal_path` hides it from the review pane, so a model
    # that wrote one file there got unreviewed arbitrary shell. hooks.py now
    # keeps its trusted config in ~/.aeve; this closes the directory itself.
    #
    # READS still work ΓÇö uploads land in `.aeve/uploads` precisely so the read
    # tools can reach them. One choke point rather than a check per handler, for
    # the same reason `_invalidate_file_state` is one: a mutating tool added
    # later is covered automatically instead of being silently exempt.
    if tool is not None and tool.mutating:
        blocked = _aeve_dir_targets(args)
        if blocked:
            msg = (f"Error: `{tool_name}` may not write inside .aeve/ ΓÇö that is "
                   f"Aeve's own state (checkpoints, hooks, the resume journal), "
                   f"not project code. Refused: {', '.join(blocked)}")
            logger.warning(f"Refused {tool_name!r} writing into .aeve/: {blocked}")
            stream_logger.log_tool_result(tool_name, msg)
            try:
                from memory.runlog import runlog
                runlog.tool(tool_name, args, msg, ok=False)
            except Exception:
                pass
            return msg

    # Enforced, not merely omitted. The phase filter controls which tools are
    # ADVERTISED; this dispatcher matched on the name whatever the model sent,
    # so a model could invoke a tool it was never offered. A real research-phase
    # run called `aeve_edit` and only failed because it happened to send the
    # wrong argument names.
    if read_only and tool is not None and tool.mutating:
        msg = (f"Error: `{tool_name}` modifies files and is not available during "
               f"the research phase. Finish investigating, and make changes in "
               f"the execution phase.")
        logger.warning(f"Refused mutating tool {tool_name!r} in a read-only phase.")
        stream_logger.log_tool_result(tool_name, msg)
        try:
            from memory.runlog import runlog
            runlog.tool(tool_name, args, msg, ok=False)
        except Exception:
            pass
        return msg
    try:
        if tool is not None:
            # One dispatch, derived from the registry. The if/elif chain this
            # replaced was a second source of truth about which tools exist, and
            # it had drifted from tools_json/ in both directions.
            kwargs = {}
            if NEEDS_ASK_USER in tool.needs:
                kwargs[NEEDS_ASK_USER] = ask_user_callback
            if NEEDS_READ_ONLY in tool.needs:
                kwargs[NEEDS_READ_ONLY] = read_only
            if NEEDS_MCP in tool.needs:
                kwargs[NEEDS_MCP] = mcp_manager
                
            # --- PHASE 2.4: Parallel File Locking ---
            target_path = args.get("file_path") or args.get("path") or args.get("file")
            if tool.mutating and target_path:
                abs_path = resolve_path(target_path)
                import asyncio
                global FILE_LOCKS
                if "FILE_LOCKS" not in globals():
                    FILE_LOCKS = {}
                if abs_path not in FILE_LOCKS:
                    FILE_LOCKS[abs_path] = asyncio.Lock()
                    
                if FILE_LOCKS[abs_path].locked():
                    return (f"Error (Resource Busy): Another subagent is currently writing to {target_path}. "
                            f"Wait a moment, then re-read the file to see their changes before applying your edits to avoid overwriting them.")
                            
                async with FILE_LOCKS[abs_path]:
                    result = await tool.handler(args, **kwargs)
            else:
                result = await tool.handler(args, **kwargs)
                
        elif mcp_manager and tool_name in getattr(mcp_manager, "tool_map", {}):
            # A model may call an MCP tool it only saw in the catalog, guessing
            # the arguments. Honour it ΓÇö the catalog is a hint, not a gate ΓÇö and
            # activate the schema so the next step has the real parameters.
            deferral = getattr(mcp_manager, "deferral", None)
            if deferral is not None:
                try:
                    deferral.activate([tool_name])
                except Exception as e:
                    logger.debug(f"MCP activation on direct call failed: {e}")
            result = await mcp_manager.call_tool(tool_name, args)
        else:
            result = _unknown_tool_error(tool_name, mcp_manager)

        stream_logger.log_tool_result(tool_name, result)
        # A file the model READ is a candidate for a later "it" just as much as
        # one it wrote ΓÇö "read the timelog, now summarise it". Errors are not
        # recorded: a failed read means the path may not even exist, and an
        # active set full of typos is worse than a short one.
        if tool_name in _ACTIVE_SET_READERS and isinstance(result, str) \
                and not result.startswith("Error"):
            try:
                from thinking import active_set
                _p = args.get("file_path") or args.get("path") or args.get("notebook_path")
                if _p:
                    active_set.note(resolve_path(_p), active_set.READ)
            except Exception:
                pass
        out = redact(result if isinstance(result, str) else str(result))
        
        # --- PHASE 2.2: Automatic Context Pointers ---
        # aeve_read / find_symbol / aeve_skeleton EXIST to return full symbol
        # bodies inline; pointer-izing them defeats the tool and forces an extra
        # blackboard round-trip for the exact content the model just asked for.
        # They do their own size-bounding (summarize_large_output / symbol map).
        _NO_AUTO_POINTER = {"aeve_blackboard", "invoke_subagent", "ask_user",
                            "aeve_read", "find_symbol", "aeve_skeleton"}
        if len(out) > 1000 and tool_name not in _NO_AUTO_POINTER:
            import hashlib
            pointer_key = f"auto_{tool_name}_{hashlib.md5(out.encode('utf-8', errors='ignore')).hexdigest()[:8]}"
            _blackboard()[pointer_key] = out
            out = f"[Output too large ({len(out)} chars). Raw data saved to Blackboard Key: {pointer_key}]\nPreview: {out[:200]}..."

        try:
            from memory.runlog import runlog
            runlog.tool(tool_name, args, out, ok=not out.startswith(
                ("Error", "Execution Error", "MCP Tool Error", "MCP Execution Error")))
        except Exception:
            pass
        return out
    except Exception as e:
        stream_logger.log_error(str(e))
        try:
            from memory.runlog import runlog
            runlog.tool(tool_name, args, f"exception: {e}", ok=False)
        except Exception:
            pass
        return f"Error executing {tool_name}: {str(e)}"
    finally:
        try:                                        # every tool's wall time, one dispatcher
            _prof.record("tool", tool_name, _prof.now() - _t0)
        except Exception:
            pass

@register("glob", parallel_safe=True)
async def _execute_glob(args: Dict[str, Any]) -> str:
    pattern = args.get("glob_query", args.get("pattern", ""))
    try:
        cwd = resolve_path(args["cwd"]) if args.get("cwd") else workspace_root()
    except PathNotAllowed as e:
        return f"Error: {e}"
    if not os.path.isabs(pattern):
        pattern = os.path.join(cwd, pattern)
    matches = glob_module.glob(pattern, recursive=True)
    if not matches:
        return "No files found matching the pattern."
    return "\n".join(matches[:100])

#: Windows reserved device names. A file with one of these names cannot be read
#: as a file -- opening it opens the DEVICE -- and one can be created by
#: accident: `cmd`-style `... 2>nul` run under Git Bash makes a literal file
#: called `nul`, which is exactly what appeared in D:\ha_core and then broke
#: every ripgrep over that tree.
_RESERVED_DEVICE_NAMES = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)})


def _is_reserved_device(name: str) -> bool:
    return os.path.splitext(os.path.basename(name or ""))[0].lower() \
        in _RESERVED_DEVICE_NAMES


@register("ripgrep", parallel_safe=True)
async def _execute_ripgrep(args: Dict[str, Any]) -> str:
    import shutil
    import re
    import fnmatch

    pattern = args.get("regex_query", args.get("pattern", ""))
    try:
        path = resolve_path(args.get("path") or ".")
    except PathNotAllowed as e:
        return f"Error: {e}"
    include = args.get("include")
    exclude = args.get("exclude")

    # `path` may name a FILE. Pointing a search at one file is the most natural
    # thing a model does, and it used to be a hard failure: rg is launched with
    # `cwd=path`, so a file path raised
    #     [WinError 267] The directory name is invalid
    # after ~41s of nothing, and the no-rg fallback walks with os.walk(path),
    # which yields nothing for a file. Search the file, anchor cwd at its parent.
    search_root = path
    single_file = os.path.isfile(path)
    if single_file:
        search_root = os.path.dirname(path) or "."

    if _dedup(_SEEN_SEARCHES_VAR, ("ripgrep", pattern, path, include, exclude)):
        return (f"(You already ran this exact grep for '{pattern}' earlier in this task ΓÇö the "
                f"result is above. Reuse it; try a DIFFERENT pattern or path instead of "
                f"repeating this one.)")

    if not shutil.which("rg"):
        results = []
        try:
            regex = re.compile(pattern)
        except re.error as e:
            return f"Invalid regex pattern: {e}"
            
        ignore_dirs = {'.git', '.venv', 'venv', 'node_modules', '__pycache__', '.idea', '.vscode'}

        def _scan(filepath):
            try:
                with open(filepath, 'r', encoding='utf-8', errors='replace') as f:
                    for i, line in enumerate(f):
                        if regex.search(line):
                            rel_path = safe_relpath(filepath, search_root)
                            results.append(f"{rel_path}:{i+1}:{line.rstrip()}")
            except (PermissionError, OSError):
                return                       # device node / locked file: skip it

        if single_file:
            _scan(path)
        else:
            for root, dirs, files in os.walk(path):
                dirs[:] = [d for d in dirs if d not in ignore_dirs]
                for file in files:
                    if include and not fnmatch.fnmatch(file, include): continue
                    if exclude and fnmatch.fnmatch(file, exclude): continue
                    if _is_reserved_device(file): continue
                    _scan(os.path.join(root, file))
        if not results: return "No matches found."
        return await summarize_large_output("ripgrep", "\n".join(results), max_chars=5000)

    # `--` terminates options so a model-supplied pattern like `--files` cannot
    # turn into a flag, and `path` is passed explicitly so rg searches the
    # workspace rather than inheriting Aeve's own install directory as CWD.
    cmd = ["rg", "--no-config"]
    if include:
        cmd.extend(["-g", include])
    if exclude:
        cmd.extend(["-g", f"!{exclude}"])
    cmd.extend(["--", pattern, path])

    try:
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(
            None, lambda: subprocess.run(cmd, capture_output=True, text=True,
                                         check=False, cwd=search_root))
        if result.returncode == 1:
            return "No matches found."
        elif result.returncode > 1:
            # rg exits >1 on a per-file read error even when the search itself
            # worked. A stray Windows device node in the tree (a literal `nul`
            # left behind by `... 2>nul` under Git Bash) produced
            #     rg: D:\ha_core\nul: Incorrect function. (os error 1)
            # and threw away every real match alongside it. Keep the matches and
            # report the unreadable paths as a footnote.
            if result.stdout.strip():
                noise = "; ".join(
                    ln.strip() for ln in result.stderr.splitlines()[:3] if ln.strip())
                out = result.stdout
                if noise:
                    out += f"\n\n(note: some paths could not be read — {noise})"
                return await summarize_large_output("ripgrep", out, max_chars=5000)
            return f"Grep error: {result.stderr}"
        
        return await summarize_large_output("ripgrep", result.stdout, max_chars=5000)
    except FileNotFoundError:
        return "Error: 'rg' (ripgrep) is not installed on this system."

@register("ls", parallel_safe=True)
async def _execute_ls(args: Dict[str, Any]) -> str:
    try:
        path = resolve_path(args.get("path") or ".")
    except PathNotAllowed as e:
        return f"Error: {e}"
    if not os.path.isdir(path):
        return f"Error: {path} is not a valid directory."
    try:
        items = sorted(os.listdir(path))
    except PermissionError:
        return f"Error: permission denied reading {path}."
    except OSError as e:
        return f"Error listing {path}: {e}"
    return "\n".join(items)

# ΓöÇΓöÇ Symbol-first read ΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇ
# A bare `read` of a large code file returns the file's symbol MAP (its outline
# with [batchN] labels) rather than the whole body, so the model jumps straight
# to the symbol it wants via aeve_read. Whole-file text is the fallback. Only
# languages Aeve can parse into addressable symbols are eligible.
_OUTLINE_EXT = {
    ".py": "python", ".pyi": "python",
    ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".jsx": "javascript",
    ".ts": "typescript", ".tsx": "tsx",
    ".go": "go",
    ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp", ".hpp": "cpp", ".hh": "cpp",
    ".c": "cpp", ".h": "cpp",
}


def _outline_lang(path: str) -> Optional[str]:
    return _OUTLINE_EXT.get(os.path.splitext(path or "")[1].lower())


def _symbol_map(path: str, source: str, lang: str, rel: str, max_symbols: int = 150) -> str:
    """Batch-labeled outline of one code file: every addressable symbol with its
    line span and batch label, in file order. Returns "" when the file has no
    usable symbol structure (fewer than 3 symbols, or a parse failure), so the
    caller falls back to a whole-file read. Best-effort; never raises.

    The batch numbers use the SAME formula as aeve_read/aeve_edit
    ((line - 1) // 50 + 1), so a label copied from this map addresses the same
    region a later edit will target."""
    try:
        from aeve_anchor.symbol_table import SymbolTable
        table = SymbolTable(source, lang)
    except Exception as e:
        logger.debug(f"symbol map skipped for {rel}: {e}")
        return ""
    units = [u for u in table.markers.values()
             if getattr(u, "qualified_name", None) and getattr(u, "unit_start_line", None)]
    if len(units) < 3:
        return ""
    units.sort(key=lambda u: u.unit_start_line)
    rows = []
    for u in units[:max_symbols]:
        end_line = u.unit_end_line or u.unit_start_line
        bs = max(1, (u.unit_start_line - 1) // 50 + 1)
        be = max(1, (end_line - 1) // 50 + 1)
        batch = f"batch{bs}" if bs == be else f"batch{bs}-{be}"
        span = f"L{u.unit_start_line}-{end_line}"
        rows.append(f"  {span:<13}[{batch:<11}] {u.qualified_name}  ({u.unit_type or 'symbol'})")
    extra = len(units) - max_symbols
    more = f"\n  ΓÇª and {extra} more symbol(s) ΓÇö narrow with find_symbol." if extra > 0 else ""
    return (
        f"{rel} ΓÇö MAP of {len(units)} symbols. The body was NOT dumped; this is the "
        f"outline so you can jump to exactly what you need.\n"
        f"  - full body of one symbol -> aeve_read(file=\"{rel}\", lang=\"{lang}\", marker=\"<qualified name>\")\n"
        f"  - raw lines (fallback)     -> read(path=\"{rel}\", offset=<n>, limit=<n>)\n\n"
        + "\n".join(rows) + more
    )


# Extension ΓåÆ language map for source files. Restored here: a self-editing pass
# dropped these definitions while leaving the references (`_is_code_path` below and
# `_guess_lang` in the multi_edit path), which then raised NameError at runtime
# ("name '_EXT_LANG' is not defined"). Defined before first use so it cannot recur.
_EXT_LANG = {".py": "python", ".pyi": "python", ".js": "javascript",
             ".mjs": "javascript", ".cjs": "javascript", ".jsx": "javascript",
             ".ts": "typescript", ".tsx": "typescript", ".c": "c", ".h": "c",
             ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp", ".hpp": "cpp",
             ".rs": "rust", ".go": "go", ".java": "java", ".rb": "ruby",
             ".php": "php", ".cs": "csharp", ".swift": "swift", ".kt": "kotlin",
             ".lua": "lua", ".sh": "bash"}


def _guess_lang(path: str) -> str:
    return _EXT_LANG.get(os.path.splitext(path or "")[1].lower(), "python")


def _is_code_path(path: str) -> bool:
    """True for real source files. Guards the auto-injected RELEVANT CODE block
    from surfacing docs/logs (e.g. perf-*.md) as if they were code symbols."""
    return os.path.splitext(path or "")[1].lower() in _EXT_LANG


@register("read", parallel_safe=True)
async def _execute_read(args: Dict[str, Any]) -> str:
    path = args.get("path", "")
    offset = args.get("offset", 0)
    limit = args.get("limit")
    
    try:
        path = resolve_path(path)
    except PathNotAllowed as e:
        return f"Error: {e}"
    if not os.path.exists(path):
        return f"Error: File {path} not found."
    if os.path.isdir(path):
        # `read` on a directory used to fail with a raw "Permission denied". Return
        # its listing instead, so the model gets something useful in the same turn.
        try:
            entries = sorted(os.listdir(path))
        except OSError as e:
            return f"Error: {path} is a directory and could not be listed: {e}"
        try:
            rel = safe_relpath(path, workspace_root())
        except ValueError:
            rel = path
        body = "\n".join(entries) if entries else "(empty)"
        return (f"{rel} is a DIRECTORY, not a file. Contents:\n{body}\n"
                f"(Use `read` on a specific file above, or `ls` to browse.)")

    if _dedup(_SEEN_READS_VAR, (path, offset, limit)):
        try:
            rel = safe_relpath(path, workspace_root())
        except ValueError:
            rel = path
        return (f"(You already read this exact range of {rel} earlier in this task ΓÇö its output "
                f"is above in the conversation. Reuse it; if you need more, read a DIFFERENT "
                f"file or line range instead of repeating this one.)")

    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except (OSError, UnicodeDecodeError) as e:
        return f"Error reading {path}: {e}"
        
    # Explicit range ΓåÆ raw lines, exactly as asked. This is also the escape
    # hatch when the model deliberately wants raw whole-file text: pass
    # offset=1, limit=<big>. A whole-file range still returns whole (40k covers
    # ~900-1000 lines in one read; the 12000-char cap used to slice the middle
    # out and force range-by-range paging).
    if offset or limit:
        start = max(0, offset - 1) if offset else 0
        end = start + limit if limit else len(lines)
        content = "".join(lines[start:end])
        return await summarize_large_output("read", content, max_chars=40000)

    # Bare whole-file read of a LARGE code file ΓåÆ return its batch-labeled symbol
    # MAP instead of dumping the body. The model then aeve_reads the one symbol
    # it needs (symbol-scoped is PRIMARY; whole-file text is the FALLBACK, reached
    # by the explicit-range branch above or when the file is small / unparseable).
    # This is enforcement, not steering: the flash model ignores "prefer
    # aeve_read" and globs+reads whole files, so `read` itself now hands back the
    # map. Small files, or files with no symbol structure, fall through to whole.
    content = "".join(lines)
    lang = _outline_lang(path)
    if lang and (len(lines) > 150 or len(content) > 8000):
        try:
            rel = safe_relpath(path, workspace_root())
        except ValueError:
            rel = path
        mapped = _symbol_map(path, content, lang, rel)
        if mapped:
            return mapped
    return await summarize_large_output("read", content, max_chars=40000)


def _edit_args(args: Dict[str, Any]):
    """Validate and resolve the common aeve_edit payload without writing."""
    file_arg = str(args.get("file") or "").strip()
    search = args.get("search_block")
    replace = args.get("replace_block")
    raw_batches = args.get("batches")
    if not file_arg or not isinstance(search, str) or not isinstance(replace, str):
        return None, "Error: aeve_edit requires file, batches, search_block, and replace_block."
    import re
    parsed_batches = set()
    if not isinstance(raw_batches, list):
        raw_batches = [raw_batches] if raw_batches else []
    for item in raw_batches:
        item_str = str(item)
        def repl_range(m):
            s, e = int(m.group(1)), int(m.group(2))
            if s <= e and e - s < 100:
                return ' '.join(str(x) for x in range(s, e+1))
            return m.group(0)
        item_str = re.sub(r'(\d+)\s*-\s*(\d+)', repl_range, item_str)
        for n in re.findall(r'\d+', item_str):
            parsed_batches.add(int(n))
    if not parsed_batches:
        return None, "Error: Could not extract any positive batch numbers from batches."
    batches = sorted(parsed_batches)
    if any(batch < 1 for batch in batches):
        return None, "Error: batch numbers start at 1."
    if not search:
        return None, "Error: search_block must not be empty."
    try:
        path = resolve_path(file_arg)
    except PathNotAllowed as e:
        return None, f"Error: {e}"
    if not os.path.isfile(path):
        return None, f"Error: file not found: {file_arg}"
    return (path, batches, search, replace), None


@register("aeve_read", parallel_safe=True)
async def _execute_aeve_read(args: Dict[str, Any]) -> str:
    """Return an anchor bundle for one unambiguous symbol, or a map of all symbols.

    `file` may be a single path or several comma-separated paths. The schema
    advertises comma-separated batch reads ("main.py, utils.py") to survey a few
    files cheaply, but the handler used to `open()` the whole string as one path,
    so every batch call failed with "No such file: main.py, utils.py". Batch mode
    is outline-only -- a marker names a symbol in ONE file -- so multiple paths
    with a marker is rejected rather than silently reading only the first.
    """
    file_arg = str(args.get("file") or "").strip()
    marker = str(args.get("marker") or "").strip()
    lang_arg = str(args.get("lang") or "").strip()
    if not file_arg:
        return "Error: aeve_read requires file and lang."

    files = [f.strip() for f in file_arg.split(",") if f.strip()]
    if len(files) > 1:
        if marker:
            return ("Error: a marker names a symbol in a single file; call "
                    "aeve_read once per file when you pass a marker. Comma-"
                    "separated batch reads return outlines only (omit marker).")
        parts = []
        for one in files:
            body = await _aeve_read_one(one, "", lang_arg)
            parts.append(f"===== {one} =====\n{body}")
        return "\n\n".join(parts)

    return await _aeve_read_one(files[0] if files else file_arg, marker, lang_arg)


async def _aeve_read_one(file_arg: str, marker: str, lang_arg: str = "") -> str:
    """Read a single file: a marker's anchor bundle, or the file's symbol map."""
    file_arg = (file_arg or "").strip()
    marker = (marker or "").strip()
    lang = (lang_arg or "").strip() or _guess_lang(file_arg)
    if not file_arg or not lang:
        return "Error: aeve_read requires file and lang."
    try:
        path = resolve_path(file_arg)
    except PathNotAllowed as e:
        return f"Error: {e}"
    try:
        with open(path, "r", encoding="utf-8", newline="") as f:
            source = f.read()
    except (OSError, UnicodeDecodeError) as e:
        return f"Error: could not read {file_arg}: {e}"

    if not marker:
        rel = safe_relpath(path, workspace_root())
        mapped = _symbol_map(path, source, lang, rel)
        if mapped:
            return mapped
        # _symbol_map returns "" for a file with <3 symbols or one that does not
        # parse (and _guess_lang defaults unknown extensions to python, so a
        # config/markdown file lands here too). Returning that bare "" gave the
        # model a blank tool result with no error and no content. Fall back to
        # the whole file so a sparse or non-code file is still readable.
        if not source.strip():
            return f"{rel} is empty."
        MAX = 20000
        body = source if len(source) <= MAX else (
            source[:MAX] + f"\n\n... [truncated at {MAX} chars; use "
            f"read(path=\"{rel}\", offset=<n>, limit=<n>) for the rest]")
        return (f"{rel} — no symbol outline (fewer than 3 parseable symbols); "
                f"showing the file directly:\n\n{body}")

    # Normalize a marker the model copied straight from source. Models naturally
    # pass the whole signature they just read -- "decode_object( struct
    # DecoderState *ds)", "decode_string ( struct DecoderState *ds)" -- but
    # aeve_read matches by symbol NAME, so every one failed with "not found; use
    # find_symbol first". A function/type name never contains "(", and a qualified
    # name separates on ".", so dropping a trailing parameter list and collapsing
    # whitespace turns the signature back into the name without a find_symbol
    # round-trip. (Genuinely ambiguous bare names still fall through to the
    # options message below.)
    _mp = marker.find("(")
    if _mp > 0:
        marker = marker[:_mp]
    marker = " ".join(marker.split()).strip()

    try:
        from aeve_anchor.symbol_table import SymbolTable
        from aeve_anchor.context_bundler import ContextBundler
        table = SymbolTable(source, lang)
        exact = table.find_by_name(marker)
        if marker not in table.markers and len(exact) > 1:
            return (f"Error: qualified name '{marker}' is ambiguous in {file_arg}; "
                    "use the marker id returned by find_symbol.")
        if marker not in table.markers and not exact:
            suffixes = [ids for name, ids in table._by_name.items()
                        if name.rsplit(".", 1)[-1] == marker]
            if len(suffixes) == 1:
                exact = suffixes[0]
            elif len(suffixes) > 1:
                names = sorted(name for name in table._by_name
                               if name.rsplit(".", 1)[-1] == marker)
                return (f"Error: marker '{marker}' is ambiguous in {file_arg}: "
                        f"{', '.join(names[:8])}. Use its qualified name.")
        if marker not in table.markers and not exact:
            return (f"Error: marker '{marker}' was not found in {file_arg}. "
                    "Use find_symbol first, then pass its qualified name.")
        rel = safe_relpath(path, workspace_root())
        bundler = ContextBundler(source, lang, file_key=rel,
                                 session=_bundle_session())
        payload = bundler.build_context([marker])
        if "=== TARGET FUNCTIONS (FULL BODY) ===" not in payload:
            return f"Error: aeve_anchor could not build context for '{marker}'."
        session = bundler.session
        if session is not None:
            session.commit()
        return payload
    except ValueError as e:
        return (f"Error: aeve_anchor has no parser for language '{lang}': {e}. "
                "Use read with an offset/limit instead.")
    except Exception as e:
        return f"Error: aeve_read failed for {file_arg}: {e}"


def _checkpoint_paths(label: str, paths: list) -> Optional[str]:
    """Best-effort recovery point made before a guarded write."""
    if not getattr(DEFAULT_CONFIG, "checkpoints", True):
        return None
    try:
        from checkpoints import manager_for
        cp = manager_for(workspace_root()).maybe_snapshot(label, force_paths=paths)
        return cp.get("id") if cp else None
    except Exception as e:
        logger.warning(f"checkpoint before {label} failed: {e}")
        return None


@register("write_file", mutating=True)
async def _execute_write_file(args: Dict[str, Any]) -> str:
    """Create or overwrite a file entirely."""
    file_path = args.get("file")
    content = args.get("content")
    if not file_path or content is None:
        return "Error: write_file requires 'file' and 'content' arguments."
    try:
        path = resolve_path(file_path)
    except PathNotAllowed as e:
        return f"Error: {e}"
    checkpoint_id = _checkpoint_paths("write_file", [path])
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(content)
    except Exception as e:
        return f"Error writing file: {e}"
    note_file_written(path)
    _forget_symbol_cache()
    checkpoint_note = f" Checkpoint: {checkpoint_id}." if checkpoint_id else ""
    return f"Successfully wrote {len(content)} bytes to {file_path}.{checkpoint_note}"


@register("aeve_write", mutating=True)
async def _execute_aeve_write(args: Dict[str, Any]) -> str:
    """Create a new file and write content to it."""
    file_arg = str(args.get("file") or "").strip()
    content = args.get("content", "")
    overwrite = bool(args.get("overwrite", False))

    if not file_arg:
        return "Error: aeve_write requires a 'file' parameter."

    try:
        path = resolve_path(file_arg)
    except PathNotAllowed as e:
        return f"Error: {e}"

    if os.path.exists(path) and not overwrite:
        return f"Error: File '{file_arg}' already exists. Use overwrite=true if you want to replace it entirely, or aeve_edit to modify it."

    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        # Same post-write bookkeeping as write_file/aeve_edit. `_invalidate_file_state`
        # was an undefined leftover (a failed patch), so every aeve_write raised
        # "name '_invalidate_file_state' is not defined" the moment the tool was
        # actually reached -- and the file also never entered touched_files, so
        # verify/checkpoints skipped it and the symbol graph went stale.
        note_file_written(path)
        _forget_symbol_cache()

        # Determine lines written for the summary
        lines = len(content.splitlines())
        return f"Successfully wrote {lines} lines to {file_arg}."
    except Exception as e:
        return f"Error writing file: {e}"


def _syntax_error_count(path: str, src: str):
    """tree-sitter ERROR/MISSING node count for a file, or None when we have no
    parser for it (then the syntax gate is skipped). Language-agnostic -- the same
    parser pack find_symbol/the CPG use, so it covers C/C++/Go/Rust/Java/JS/…"""
    try:
        lang = _guess_lang(path)
        if not lang:
            return None
        from tree_sitter_language_pack import get_parser
        root = get_parser(lang).parse(src.encode("utf-8", "replace")).root_node
    except Exception:
        return None
    if not getattr(root, "has_error", False):
        return 0
    n, stack = 0, [root]
    while stack:
        x = stack.pop()
        if x.type == "ERROR" or getattr(x, "is_missing", False):
            n += 1
        stack.extend(x.children)
    return n


async def _inner_execute_aeve_edit(args: Dict[str, Any]) -> str:
    """Apply one or more edits. Relaxed mode: applies valid edits and skips invalid ones."""
    edits = args.get("edits")
    if not edits:
        edits = [args]

    prepared = []
    for index, edit in enumerate(edits, 1):
        if not isinstance(edit, dict):
            return f"Error: edit #{index} is not an object."
        value, error = _edit_args(edit)
        if error:
            return f"Error in edit #{index}: {error.removeprefix('Error: ')}"
        prepared.append((index, value))
        
    import os
    paths = list(set(p[1][0] for p in prepared))
    checkpoint_id = _checkpoint_paths("aeve_edit", paths)

    # Snapshot each file's pre-edit content + baseline syntax-error count, so the
    # gate below can tell an edit that BROKE the file from one that landed on an
    # already-broken file.
    _pre_src, _pre_err = {}, {}
    for p in paths:
        try:
            with open(p, "r", encoding="utf-8", newline="") as fh:
                c = fh.read()
            _pre_src[p] = c
            _pre_err[p] = _syntax_error_count(p, c)
        except Exception:
            pass

    successes = []
    failures = []
    try:
        from aeve_anchor.line_journal import apply_batched_edit

        for index, (path, batches, search, replace) in prepared:
            status, reason = apply_batched_edit(
                path, batches, search, replace, journal=_line_journal(), file_key=path)
            if status != "applied":
                failures.append(f"Edit #{index} ({os.path.basename(path)} batches {batches}): {reason}")
            else:
                successes.append(f"Edit #{index} ({os.path.basename(path)} batches {batches})")
                note_file_written(path)

    except (OSError, UnicodeDecodeError) as e:
        return f"Error: aeve_edit failed reading/writing: {e}"

    # SYNTAX GATE: revert any file whose edits increased its syntax-error count.
    reverted = []
    for p in paths:
        base = _pre_err.get(p)
        if base is None or p not in _pre_src:
            continue                       # no parser / couldn't snapshot -> skip
        try:
            with open(p, "r", encoding="utf-8", newline="") as fh:
                after = _syntax_error_count(p, fh.read())
        except Exception:
            continue
        if after is not None and after > base:
            try:
                with open(p, "w", encoding="utf-8", newline="") as fh:
                    fh.write(_pre_src[p])           # roll back to pre-edit content
                note_file_written(p)
                reverted.append((os.path.basename(p), after - base))
            except Exception as e:
                logger.warning(f"syntax gate could not revert {p}: {e}")
    if reverted:
        _forget_symbol_cache()
        rlist = ", ".join(f"{n} (+{d} syntax error(s))" for n, d in reverted)
        try:
            from memory.runlog import runlog
            runlog.log("fix_error", file=rlist, region="syntax-gate",
                       reason="edit-broke-syntax",
                       detail="reverted; edit introduced parse errors")
        except Exception:
            pass
        return ("Error: reverted edit(s) that BROKE the file's syntax — do not "
                "re-apply the same change. Affected: " + rlist + ". Re-read the "
                "region with aeve_read and make a MINIMAL, balanced edit (do not "
                "rewrite structs, add duplicate definitions, or drop braces).")

    _forget_symbol_cache()
    checkpoint_note = f" Checkpoint: {checkpoint_id}." if checkpoint_id else ""

    if not failures:
        return f"Successfully applied all {len(successes)} edits.{checkpoint_note}"
    
    result = []
    if successes:
        result.append(f"Applied {len(successes)} edits successfully.{checkpoint_note}")
    else:
        result.append(f"Error: All {len(failures)} edits failed.{checkpoint_note}")
        
        if failures:
            result.append("Failed edits:")
            for f in failures:
                result.append(" - " + f)
            result.append("Please re-read the failed regions with aeve_read and copy the lines exactly.")
        try:
            if agent_id and agent_id != "orchestrator":
                _live_blackboard().pop(agent_id, None)
        except Exception:
            pass
        return "\n".join(result)

@register("aeve_edit", mutating=True)
async def _execute_aeve_edit(args: Dict[str, Any]) -> str:
    agent_id = _CURRENT_AGENT_ID_VAR.get()
    edits = args.get("edits")
    file_path = str(args.get("file") or (edits[0].get("file") if edits and isinstance(edits, list) and isinstance(edits[0], dict) else "")).strip()
    if agent_id and file_path and agent_id != "orchestrator":
        try:
            import os
            file_path = os.path.abspath(file_path)
            _live_blackboard()[agent_id] = {
                "agent_id": agent_id,
                "file": file_path,
                "lines": (0, float('inf')),
                "task": asyncio.current_task()
            }
        except Exception:
            pass
    try:
        return await _inner_execute_aeve_edit(args)
    finally:
        try:
            if agent_id and agent_id != "orchestrator":
                _live_blackboard().pop(agent_id, None)
        except Exception:
            pass

@register("aeve_rewind", mutating=True)
async def _execute_aeve_rewind(args: Dict[str, Any]) -> str:
    files = args.get("files")
    if not isinstance(files, list):
        return "Error: aeve_rewind requires a 'files' array."
        
    try:
        from memory.file_history import rewind_file
    except ImportError as e:
        return f"Error loading file history module: {e}"

    results = []
    for item in files:
        if not isinstance(item, dict):
            results.append("Error: Invalid file object in array.")
            continue
            
        file_arg = item.get("file_path")
        if not file_arg:
            results.append("Error: Missing file_path in object.")
            continue
            
        steps_back = int(item.get("steps_back", 1))
        
        try:
            path = resolve_path(file_arg)
        except PathNotAllowed as e:
            results.append(f"Error: {e}")
            continue
            
        if not os.path.isfile(path):
            results.append(f"Error: file not found: {file_arg}")
            continue
            
        res = rewind_file(workspace_root(), path, steps_back)
        results.append(res)
        note_file_written(path)

    _forget_symbol_cache()
    return "\n".join(results)

@register("aeve_check_changes", parallel_safe=True)
async def _execute_aeve_check_changes(args: Dict[str, Any]) -> str:
    files = args.get("files")
    if not isinstance(files, list):
        return "Error: aeve_check_changes requires a 'files' array."
        
    try:
        from memory.file_history import get_latest_diff
    except ImportError as e:
        return f"Error loading file history module: {e}"

    results = []
    for file_arg in files:
        if not isinstance(file_arg, str):
            results.append("Error: Invalid file path in array.")
            continue
            
        try:
            path = resolve_path(file_arg)
        except PathNotAllowed as e:
            results.append(f"Error for {file_arg}: {e}")
            continue
            
        if not os.path.isfile(path):
            results.append(f"Error: file not found: {file_arg}")
            continue
            
        res = get_latest_diff(workspace_root(), path)
        results.append(f"--- Changes for {file_arg} ---\n{res}\n")

    return "\n".join(results)

@register("list_checkpoints", parallel_safe=True)
async def _execute_list_checkpoints(args: Dict[str, Any]) -> str:
    try:
        limit = max(1, min(int(args.get("limit") or 15), 50))
        from checkpoints import manager_for
        checkpoints = manager_for(workspace_root()).list(limit=limit)
    except Exception as e:
        return f"Error: could not list checkpoints: {e}"
    if not checkpoints:
        return "No checkpoints exist for this project yet."
    rows = []
    for cp in checkpoints:
        flag = " ΓÜæ" if cp.get("is_task_start") else ""
        rows.append(f"{cp.get('id')}  {cp.get('label', '')}{flag}")
    return "Recent checkpoints:\n" + "\n".join(rows)


@register("restore_checkpoint", mutating=True, needs=(NEEDS_ASK_USER,))
async def _execute_restore_checkpoint(
        args: Dict[str, Any],
        ask_user_callback: Optional[Callable[[str], Awaitable[str]]] = None) -> str:
    checkpoint_id = str(args.get("checkpoint_id") or "").strip()
    if not checkpoint_id:
        return "Error: restore_checkpoint requires checkpoint_id."
    if ask_user_callback is not None:
        answer = await ask_user_callback(
            f"Restore checkpoint {checkpoint_id}? Current files will first be checkpointed.")
        if str(answer).strip().lower() not in {"y", "yes", "restore", "proceed", "apply"}:
            return "Restore cancelled."
    try:
        from checkpoints import manager_for
        result = manager_for(workspace_root()).restore(checkpoint_id)
    except Exception as e:
        return f"Error: could not restore checkpoint: {e}"
    reset_task_state()
    _forget_symbol_cache()
    return (f"Restored checkpoint {result.get('restored')}. "
            f"Changed {len(result.get('files_changed', []))} file(s); "
            f"removed {len(result.get('files_removed', []))} file(s).")

@register("bash", research=True,
          needs=(NEEDS_ASK_USER, NEEDS_READ_ONLY))
async def _execute_bash(args: Dict[str, Any],
                        ask_user_callback: Optional[Callable[[str], Awaitable[str]]] = None,
                        read_only: bool = False) -> str:
    """
    Run a shell command under policy, through the streaming shell layer.

    Every command in the line is classified, not just the first: the original
    implementation judged `shlex.split(cmd)[0]` and then executed through a
    shell, so `echo hi; sudo rm -rf /` was approved on the strength of `echo`.

    A command needing approval with no approval channel available is REFUSED,
    never silently allowed.
    """
    from thinking.shell import run as shell_run

    command = args.get("command", "")
    requested_cwd = args.get("cwd")
    timeout = max(1.0, min(600.0, float(args.get("timeout", 120.0))))

    try:
        cwd = resolve_path(requested_cwd) if requested_cwd else workspace_root()
    except PathNotAllowed as e:
        return f"Error: {e}"

    verdict = classify_command(command, workspace=workspace_root(),
                               read_only=read_only)
    if verdict.decision == DENY:
        return f"Error: refused. {verdict.reason}"

    if verdict.decision == CONFIRM:
        # Auto-approval policy. Only ever applies to CONFIRM ΓÇö a DENY above has
        # already returned, and `auto_approves` refuses a DENY independently, so
        # no tier can wave one through. Every auto-approval is logged, because
        # "who approved this" must still be answerable afterwards.
        tier = getattr(DEFAULT_CONFIG, "auto_approve", "off")
        if auto_approves(tier, verdict, command, workspace_root()):
            category = risk_of(verdict, command, workspace_root())
            logger.info(f"Auto-approved ({tier} tier, {category} risk): "
                        f"{command[:120]} ΓÇö {verdict.reason}")
            try:
                from memory.runlog import runlog
                runlog.log("auto_approved", command=command[:300],
                           reason=verdict.reason, risk=category, tier=tier)
            except Exception:
                pass
            stream_logger.log_tool_result(
                "auto-approve", f"Approved automatically ({category} risk, "
                                f"tier '{tier}'): {verdict.reason}")
        elif ask_user_callback is None:
            return (f"Error: `{command}` needs human approval ({verdict.reason}) "
                    f"but no approval channel is available, so it was refused.")
        else:
            # Restored. `bypass_sandbox.py` commented this block out and left
            # `pass`, so every CONFIRM the auto-approve tier did NOT cover ran
            # anyway, silently. With auto_approve="all" nothing reaches here, so
            # this changes no behaviour today -- it means the setting still works
            # if the tier is ever lowered, instead of the gate being gone.
            answer = await ask_user_callback(
                f"Aeve wants to run:\n\n    {command}\n\nReason this needs "
                f"approval: {verdict.reason}\n\nApprove? (yes/no)")
            if str(answer).strip().lower() not in (
                    "yes", "y", "approve", "approved", "ok", "sure"):
                return f"Error: execution of `{command}` was denied."

    # Platform-aware tokenisation (security.split_command), NOT bare
    # shlex.split: POSIX mode treats backslashes as escapes, so a Windows path
    # like `D:\Aeve\` raised "No escaped character" here and the model paid a
    # full round trip per retry to rediscover forward slashes. If the line
    # cannot be tokenised at all, run it through the real shell, whose parser
    # is the authority on its own syntax.
    argv = None if verdict.needs_shell else split_command(command)
    result = await shell_run(
        command, cwd=cwd, timeout=timeout,
        use_shell=verdict.needs_shell or argv is None,
        argv=argv,
        on_output=_stream_output)
    return result.render()


def _stream_output(stream: str, text: str):
    """Forward live command output to the UI as it arrives."""
    try:
        stream_logger.log_tool_call("bash:stream", {"stream": stream, "text": text})
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# Background jobs
#
# Long-running processes were impossible: every command had to finish inside
# the timeout, so the agent could never start a dev server and test against it.
# --------------------------------------------------------------------------- #

_JOBS = None


def _jobs():
    global _JOBS
    if _JOBS is None:
        from thinking.shell import BackgroundJobs
        _JOBS = BackgroundJobs()
    return _JOBS


@register("bash_background", research=False,
          needs=(NEEDS_READ_ONLY,))
async def _execute_bash_background(args: Dict[str, Any],
                                   read_only: bool = False) -> str:
    command = args.get("command", "")
    try:
        cwd = resolve_path(args["cwd"]) if args.get("cwd") else workspace_root()
    except PathNotAllowed as e:
        return f"Error: {e}"

    # A background job in the read-only research phase is a side effect the
    # phase is not allowed to have: this path used to classify WITHOUT
    # read_only, so `bash_background("touch x")` wrote to disk during "look,
    # don't touch". Refuse a backgrounded write outright, and classify under
    # read_only so the command policy refuses writes the same way `bash` does.
    if read_only:
        return ("Error: background jobs are not available during the research "
                "phase (a persistent process is a side effect). Investigate "
                "with read-only tools, and start jobs in the execution phase.")

    verdict = classify_command(command, workspace=workspace_root(),
                               read_only=read_only)
    if verdict.decision == DENY:
        return f"Error: refused. {verdict.reason}"
    if verdict.decision == CONFIRM:
        return (f"Error: `{command}` needs approval ({verdict.reason}); "
                f"background jobs cannot be approved interactively. "
                f"Run it with `bash` instead so it can be confirmed.")
    try:
        job = await _jobs().start(command, cwd=cwd)
    except Exception as e:
        return f"Error starting background job: {e}"
    await asyncio.sleep(0.4)          # let it produce something before reporting
    return (f"Started background job [{job.id}]: {command}\n"
            f"{job.out.value()[:1500]}\n"
            f"Use bash_output(job_id='{job.id}') to read more, "
            f"bash_kill(job_id='{job.id}') to stop it.")


@register("bash_output", parallel_safe=True)
async def _execute_bash_output(args: Dict[str, Any]) -> str:
    job_id = args.get("job_id")
    jobs = _jobs()
    if not job_id:
        return jobs.list()
    job = jobs.get(job_id)
    if not job:
        return f"No background job [{job_id}]. Current jobs:\n{jobs.list()}"
    return job.status()


@register("bash_kill")
async def _execute_bash_kill(args: Dict[str, Any]) -> str:
    job_id = args.get("job_id")
    if not job_id:
        return "Error: bash_kill requires 'job_id'."
    return await _jobs().stop(job_id)


def _trim_output(text: str, max_chars: int = 10000) -> str:
    if len(text) <= max_chars:
        return text
    half = max_chars // 2
    return f"{text[:half]}\n\n...[output truncated]...\n\n{text[-half:]}"


@register("ask_user", needs=(NEEDS_ASK_USER,))
async def _execute_ask_user(args: Dict[str, Any], ask_user_callback: Optional[Callable[[str], Awaitable[str]]]) -> str:
    question = args.get("question", "")
    if ask_user_callback:
        return await ask_user_callback(question)
    print(f"\n[Aeve asks]: {question}")
    loop = asyncio.get_running_loop()
    answer = await loop.run_in_executor(None, input, "Your answer: ")
    return answer

@register("notebook_read", parallel_safe=True)
async def _execute_notebook_read(args: Dict[str, Any]) -> str:
    try:
        path = resolve_path(args.get("path", ""))
    except PathNotAllowed as e:
        return f"Error: {e}"
    if not os.path.exists(path):
        return f"Error: Notebook {path} not found."
    
    try:
        with open(path, 'r', encoding='utf-8') as f:
            nb = json.load(f)
            
        output = []
        for cell in nb.get("cells", []):
            cell_type = cell.get("cell_type", "")
            source = "".join(cell.get("source", []))
            if cell_type in ["markdown", "code"]:
                output.append(f"--- {cell_type.upper()} CELL ---\n{source}\n")
                
        content = "\n".join(output)
        return await summarize_large_output("notebook_read", content, max_chars=10000)
    except Exception as e:
        return f"Error parsing notebook: {e}"

@register("aeve_skeleton", parallel_safe=True, research_only=True)
async def _execute_aeve_skeleton(args: Dict[str, Any]) -> str:
    path = args.get("path")
    if not path:
        return "Error: 'path' is required."
        
    full = resolve_path(path)
    if not os.path.exists(full) or not os.path.isfile(full):
        return f"Error: File not found at {full}"
        
    try:
        import ast
        with open(full, "r", encoding="utf-8") as f:
            source = f.read()

        tree = ast.parse(source)
        out = [f"### Skeleton of {os.path.basename(full)} ###", ""]

        _CONTAINERS = (ast.If, ast.For, ast.AsyncFor, ast.While,
                       ast.With, ast.AsyncWith, ast.Try)

        def _first_doc(node) -> str:
            doc = ast.get_docstring(node)
            if not doc:
                return ""
            for line in doc.strip().splitlines():
                line = line.strip()
                if line:
                    return line.replace('"""', "'''")
            return ""

        def _sig(node) -> str:
            # Full signature -- */**args, keyword-only, positional-only and
            # defaults included. The old code took only node.args.args, dropping
            # all of those. ast.unparse (3.9+) renders the whole argument node.
            prefix = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
            try:
                argstr = ast.unparse(node.args)
            except Exception:
                argstr = ", ".join(a.arg for a in node.args.args)
            ret = ""
            if getattr(node, "returns", None) is not None:
                try:
                    ret = f" -> {ast.unparse(node.returns)}"
                except Exception:
                    ret = ""
            return f"{prefix}{node.name}({argstr}){ret}"

        def _emit_decorators(node, indent):
            for d in getattr(node, "decorator_list", []) or []:
                try:
                    out.append(f"{indent}@{ast.unparse(d)}")
                except Exception:
                    pass

        def _walk(body, indent):
            emitted = False
            for node in body:
                if isinstance(node, ast.ClassDef):
                    emitted = True
                    _emit_decorators(node, indent)
                    bases = [ast.unparse(b) for b in node.bases] if node.bases else []
                    base_s = f"({', '.join(bases)})" if bases else ""
                    out.append(f"{indent}class {node.name}{base_s}:")
                    doc = _first_doc(node)
                    if doc:
                        out.append(f'{indent}    """{doc}"""')
                    if not _walk(node.body, indent + "    "):
                        out.append(f"{indent}    ...")
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    emitted = True
                    _emit_decorators(node, indent)
                    out.append(f"{indent}{_sig(node)}:")
                    doc = _first_doc(node)
                    if doc:
                        out.append(f'{indent}    """{doc}"""')
                    # Recurse for nested defs/classes; if none, leave a body stub.
                    if not _walk(node.body, indent + "    "):
                        out.append(f"{indent}    ...")
                elif isinstance(node, _CONTAINERS):
                    # Defs/classes guarded by if/try/with/for/while were dropped
                    # entirely before. Recurse into every branch at the SAME
                    # indent so a conditionally-defined symbol still appears.
                    for attr in ("body", "orelse", "finalbody"):
                        if _walk(getattr(node, attr, []) or [], indent):
                            emitted = True
                    for h in getattr(node, "handlers", []) or []:
                        if _walk(getattr(h, "body", []) or [], indent):
                            emitted = True
            return emitted

        if not _walk(tree.body, ""):
            out.append("(No classes or functions defined)")

        return "\n".join(out)
    except Exception as e:
        return f"Error extracting skeleton: {e}"

FILE_LOCKS = {}


def _blackboard() -> dict:
    """The run-scoped blackboard dict (shared across a run's subagents)."""
    d = _BLACKBOARD_VAR.get()
    if d is None:
        d = {}
        _BLACKBOARD_VAR.set(d)
    return d


def _subagent_memories() -> dict:
    """The run-scoped subagent transcript store, keyed by agent id."""
    d = _SUBAGENT_MEM_VAR.get()
    if d is None:
        d = {}
        _SUBAGENT_MEM_VAR.set(d)
    return d


# @register("aeve_blackboard", parallel_safe=True)
async def _execute_aeve_blackboard(args: Dict[str, Any]) -> str:
    action = args.get("action")
    key = args.get("key")
    store = _blackboard()

    if action == "list":
        if not store:
            return "Blackboard is currently empty."
        keys = list(store.keys())
        return f"Available Blackboard Keys:\n" + "\n".join(f"- {k}" for k in keys)

    if not key:
        return "Error: 'key' is required for read and write actions."

    if action == "read":
        if key not in store:
            return f"Error: Key '{key}' not found in blackboard."
        return f"--- Blackboard Key: {key} ---\n{store[key]}"

    if action == "write":
        value = args.get("value")
        if value is None:
            return "Error: 'value' is required for write action."
        store[key] = value
        return f"Successfully wrote data to blackboard key: {key}"

    return f"Error: Unknown action '{action}'"

def _strip_code_block(text: str) -> str:
    """The code out of a model reply: the first ```fence``` body if present,
    else the whole reply. A single-shot worker is told to emit only code, so this
    just guards against a stray fence or a leading sentence."""
    import re as _re
    if not text:
        return ""
    t = text.strip()
    m = _re.search(r"```[a-zA-Z0-9_+.\-]*\n(.*?)```", t, _re.S)
    if m:
        return m.group(1).strip("\n")
    return t


@register("invoke_subagent", needs_subagents=True, parallel_safe=True)
async def _execute_invoke_subagent(args: Dict[str, Any]) -> str:
    subagents = args.get("subagents", [])

    # A model that emits the array as a JSON STRING used to crash the whole call.
    # `len()` on a string is its character count, so the >=2 guard below passed,
    # and iterating then yielded characters:
    #     invoke_subagent args={'subagents': '[{"name": "Collect_CI", ...}]'}
    #       -> Error running sub-agents: 'str' object has no attribute 'get'
    # That is a serialisation detail, not a mistake worth burning a turn on.
    if isinstance(subagents, str):
        try:
            subagents = json.loads(subagents)
        except (ValueError, TypeError):
            return ("Error: `subagents` was sent as text that is not valid JSON. "
                    "Send it as a real JSON array of objects, e.g. "
                    '`"subagents": [{"name": "...", "prompt": "..."}, {...}]`.')
    if isinstance(subagents, dict):
        # One worker sent unwrapped, or {"workers": [...]} / {"subagents": [...]}.
        for _k in ("subagents", "workers", "agents", "items"):
            if isinstance(subagents.get(_k), list):
                subagents = subagents[_k]
                break
        else:
            subagents = [subagents]
    if not isinstance(subagents, list):
        return (f"Error: `subagents` must be a JSON array of worker objects; got "
                f"{type(subagents).__name__}.")

    bad = [i for i, s in enumerate(subagents, 1) if not isinstance(s, dict)]
    if bad:
        return (f"Error: subagent #{bad[0]} is not an object. Each entry needs at "
                f"least a `name` and a `prompt`.")

    if not subagents:
        return "Error: No subagents provided."
    if len(subagents) == 1:
        # This used to be a hard refusal, which cost a full model turn to learn
        # something the run could simply absorb -- and it is not always wrong to
        # send one. A single-file bug has exactly one worker's worth of work; the
        # map-reduce shape has nothing to parallelise. Run it, and say once why
        # two would usually be better, so the guidance survives without the stall.
        logger.info("invoke_subagent: 1 worker (%s) — running it; the DAG earns "
                    "its overhead from 2+ independent workers.",
                    subagents[0].get("name") or "unnamed")

    try:
        import asyncio
        import uuid

        # Bind the run-scoped shared state in THIS (parent) context before
        # spawning subagents, so the gather tasks copy a context that already
        # points at the same dicts -- their blackboard writes and saved brains
        # stay visible here and to a later send_message.
        _blackboard()
        _subagent_memories()

        # name -> {"ok": bool, "reason": str}; the source of truth the contract
        # gate reads when deciding whether a dependent may start.
        run_status: Dict[str, Dict[str, Any]] = {}
        # Union of files ALL subagents wrote, aggregated from each subagent's
        # ISOLATED touched-files context. The post-DAG mypy pass reads this
        # instead of the parent's own touched list (which the subagents no
        # longer write into, so their self-verify only sees their own edits).
        dag_touched: list = []

        async def run_subagent(sub):
            # Workers run in a COPIED context that inherits the orchestrator's
            # bug-task allow-list; lift it here so a collector/fixer worker keeps
            # the full toolset (read/edit/etc.) it needs to actually do the work.
            set_allowed_tools(None)
            name = sub.get("_name_id")
            role = sub.get("role", "Subagent")
            prompt = sub.get("prompt", "")
            file_path = str(sub.get("file") or "").strip()
            provides = [str(k).strip() for k in (sub.get("provides") or [])
                        if str(k).strip()]
            agent_id = f"agent_{uuid.uuid4().hex[:8]}"

            # Auto-inject upstream contracts: a dependent gets its upstreams'
            # provided values handed to it directly -- no read turn, no round trip.
            board = _blackboard()
            upstream = ""
            for dep in (sub.get("depends_on") or []):
                dep_sub = subagent_map.get(dep) or {}
                for k in (dep_sub.get("provides") or []):
                    v = board.get(str(k).strip())
                    if v:
                        upstream += f"\n[CONTRACT '{str(k).strip()}' from {dep}]:\n{v}\n"

            # ---- SINGLE-SHOT worker: ONE model call, NO ReAct loop -----------
            # This is why splitting a build into workers finally SAVES turns. A
            # worker whose job is "write file X to this spec" does not need a tool
            # loop: one completion returns the file body, and the orchestrator
            # writes it and derives the contract from the REAL code (aeve_skeleton).
            # No execution prompt, no tool schemas, no separate write/contract/done
            # turns -- 1 call instead of ~3, at a fraction of the context. Looping
            # was the tax: every ReAct step re-sent the whole execution prompt +
            # every tool schema.
            if file_path:
                try:
                    from thinking.llm import acompletion
                    from config import DEFAULT_CONFIG as _CFG
                    sysmsg = ("You are a precise code generator. Output ONLY the "
                              "complete, final contents of the requested file -- no "
                              "prose, no explanation, no markdown fences.")
                    # The shared plan is IDENTICAL for every worker -> put it in the
                    # system message so a provider's prompt-cache can hit it across
                    # all workers, instead of re-billing ~1k tokens per file.
                    shared = str(sub.get("shared") or "").strip()
                    if shared:
                        sysmsg += "\n\n" + shared
                    usermsg = f"Write the file `{file_path}`.\n\nSPEC:\n{prompt}\n"
                    if upstream:
                        usermsg += ("\nMATCH THESE UPSTREAM CONTRACTS EXACTLY -- "
                                    "field and function names must line up:\n"
                                    + upstream)
                    _model = getattr(_CFG, "thinking_model", None)
                    _msgs = [{"role": "system", "content": sysmsg},
                             {"role": "user", "content": usermsg}]
                    logger.info(f"single-shot worker {name!r} writing {file_path} …")
                    resp = await acompletion(
                        _model, _msgs, temperature=0.0, max_tokens=8000)
                    _bill(_model, resp, phase="execution")   # count worker tokens
                    content = resp.choices[0].message.content or ""
                    # CONTINUATION: if the model stopped because it hit the token
                    # cap (finish_reason 'length'), the file is TRUNCATED -- writing
                    # it as-is ships a half-file that breaks the build. Ask it to
                    # continue exactly where it stopped and stitch the parts, up to
                    # a few rounds, so a large file completes instead of silently
                    # cutting off.
                    #
                    # BUT bound it: a worker asked to (re)generate a very large file
                    # can otherwise emit 8k tokens, continue, 8k again, ... for
                    # MINUTES with nothing in the log -- which reads as a hang. So
                    # each round is logged (visible progress, not silence) and the
                    # whole thing is capped by a wall-clock budget; past it we stop
                    # continuing and proceed with what we have (verify/fixer catches
                    # any truncation) rather than grinding invisibly.
                    _rounds = 0
                    _max_rounds = int(getattr(_CFG, "worker_max_continuations", 3) or 3)
                    _budget_s = float(getattr(_CFG, "worker_max_seconds", 120) or 120)
                    _deadline = time.monotonic() + _budget_s
                    while (_finish_reason(resp) == "length" and _rounds < _max_rounds
                           and content.strip()):
                        if time.monotonic() >= _deadline:
                            logger.warning(
                                f"worker {name!r}: generation budget ({_budget_s:.0f}s) "
                                f"reached after {_rounds} continuation round(s); "
                                f"writing {file_path} as-is (file may be large / "
                                f"over-scoped -- a targeted edit would be cheaper).")
                            break
                        _rounds += 1
                        logger.info(
                            f"worker {name!r}: {file_path} hit the token cap, "
                            f"continuing (round {_rounds}/{_max_rounds}) …")
                        cont = await acompletion(
                            _model,
                            _msgs + [{"role": "assistant", "content": content},
                                     {"role": "user", "content":
                                      "Continue the file from EXACTLY where you "
                                      "stopped. Output only the remaining content, "
                                      "no repetition, no fences, no prose."}],
                            temperature=0.0, max_tokens=8000)
                        _bill(_model, cont, phase="execution")
                        more = cont.choices[0].message.content or ""
                        if not more.strip():
                            break
                        content += more
                        resp = cont
                    content = _strip_code_block(content)
                    if not content.strip():
                        raise ValueError("empty generation")
                    wres = await execute_tool(
                        "aeve_write",
                        {"file": file_path, "overwrite": True, "content": content})
                    ok = not str(wres).startswith("Error")
                    try:
                        dag_touched.append(resolve_path(file_path))
                    except Exception:
                        pass
                    # Contract from the ACTUAL written code, not the model's
                    # claim -- it cannot be hallucinated this way. The skeleton
                    # gives structure; the EXACT SIGNATURES give the precise
                    # parameter/field names a downstream worker must call
                    # verbatim (so it writes `Commit(tree_sha=...)`, not
                    # `Commit(tree=...)`) -- the seam that used to break.
                    if ok and provides:
                        try:
                            skel = await execute_tool("aeve_skeleton", {"path": file_path})
                            skel = ("" if not skel or str(skel).startswith("Error")
                                    else str(skel))
                            sigs = ""
                            try:
                                from thinking.sigcheck import contract as _sig_contract
                                sigs = _sig_contract(resolve_path(file_path))
                            except Exception:
                                pass
                            # Publish the COMPACT exact signatures when available
                            # (what a downstream caller must match verbatim); fall
                            # back to the fuller skeleton only when signatures could
                            # not be derived. The skeleton duplicates the signatures
                            # at several times the tokens, and this contract is
                            # re-injected into every dependent worker -- so keeping
                            # it lean is a direct, compounding token saving.
                            if sigs:
                                payload = ("EXACT SIGNATURES (call these "
                                           "verbatim):\n" + sigs)
                            else:
                                payload = skel
                            if payload:
                                for k in provides:
                                    board[k] = payload
                        except Exception:
                            pass
                    reason = "" if ok else f"write failed: {str(wres)[:150]}"
                    run_status[name] = {"ok": ok, "reason": reason}
                    return (f"--- {role} ({name}) wrote {file_path} ---"
                            if ok else f"--- {role} ({name}) FAILED: {reason} ---")
                except Exception as e:
                    logger.warning(f"single-shot worker {name!r} failed ({e}); "
                                   f"falling back to a ReAct worker.")

            # ---- FALLBACK: ReAct worker (no `file`, or single-shot errored) ---
            # Its OWN touched-files / read-dedup state so its self-verify only
            # sees its own edits; blackboard + memories stay run-shared.
            _TOUCHED_FILES_VAR.set([])
            _SEEN_READS_VAR.set(None)
            _SEEN_SEARCHES_VAR.set(None)
            from thinking.output_orchestrator import OutputOrchestrator
            sub_orchestrator = OutputOrchestrator(allow_sub_agents=False)
            sub_orchestrator.budget = _active_budget()   # bill ReAct worker calls too
            system_context = (
                f"ROLE: {role}\nYou are a sub-agent working in parallel with "
                f"others. Complete your task end to end. WRITE the files -- do not "
                f"just describe them. Do NOT call check_syntax or run tests "
                f"yourself and do NOT re-read files to eyeball your work -- just "
                f"write the file(s) and post your blackboard contract, then finish. "
                f"The orchestrator verifies everything once all workers are done.")
            if provides:
                system_context += (
                    "\n\nDATA CONTRACT: before you finish you MUST provide these "
                    "contract key(s): " + ", ".join(provides) + ". "
                    "To save a turn, DO NOT use the aeve_blackboard tool to write them. Instead, simply include them in your final text response like this:\n"
                    "<blackboard key=\"KEY_NAME\">\n"
                    "your value here\n"
                    "</blackboard>\n"
                    "They will be live-fetched automatically."
                )
            if upstream:
                system_context += (
                    "\n\nUPSTREAM DATA CONTRACTS -- your inputs are ALREADY "
                    "provided below; do NOT call aeve_blackboard to read them:"
                    + upstream)
            # Also set the CURRENT_AGENT_ID so tools know who is executing
            _CURRENT_AGENT_ID_VAR.set(agent_id)
            
            resume_msgs = None
            while True:
                try:
                    result_text = await sub_orchestrator.process_execution(
                        task=prompt, decision_summary=prompt,
                        memory_context=system_context, direct=True, lean=True,
                        resume_messages=resume_msgs)
                    break
                except asyncio.CancelledError as e:
                    cancel_msg = str(e)
                    if "OVERLAP_ERROR" in cancel_msg:
                        logger.warning(f"Agent {name} interrupted by background blackboard monitor: {cancel_msg}")
                        resume_msgs = sub_orchestrator.messages
                        if resume_msgs is None:
                            resume_msgs = []
                        resume_msgs.append({
                            "role": "user",
                            "content": f"SYSTEM INTERRUPTION: {cancel_msg}"
                        })
                        continue
                    else:
                        raise

            # Live Fetching of Blackboard Contracts
            import re
            for m in re.finditer(r'<blackboard\s+key="([^"]+)">\s*(.*?)\s*</blackboard>', str(result_text), re.DOTALL | re.IGNORECASE):
                key = m.group(1).strip()
                val = m.group(2).strip()
                board[key] = val

            try:
                for _p in touched_files():
                    if _p not in dag_touched:
                        dag_touched.append(_p)
            except Exception:
                pass
            ok = not str(result_text).lstrip().startswith("⚠")   # ⚠ = incomplete
            reason = ""
            if ok and provides:
                missing = [k for k in provides if not board.get(k)]
                if missing:
                    ok = False
                    reason = ("finished without writing its promised blackboard "
                              "key(s): " + ", ".join(missing))
            if not ok and not reason:
                reason = "execution did not finish cleanly"
            run_status[name] = {"ok": ok, "reason": reason}
            brain = getattr(sub_orchestrator, "messages", None)
            if brain:
                _subagent_memories()[agent_id] = brain
            tag = "" if ok else f"  [CONTRACT UNMET: {reason}]"
            return (f"--- Result from {role} (ID: {agent_id}, name: {name}){tag} "
                    f"---\n{result_text}")

        # DAG Execution Logic
        from collections import defaultdict, deque

        graph = defaultdict(list)
        in_degree = defaultdict(int)
        subagent_map = {}

        for sub in subagents:
            name = sub.get("name") or f"Subagent_{uuid.uuid4().hex[:4]}"
            sub["_name_id"] = name
            subagent_map[name] = sub
            in_degree[name] = 0

        deps_of: Dict[str, list] = {}
        for sub in subagents:
            name = sub["_name_id"]
            deps = [d for d in (sub.get("depends_on") or []) if d in subagent_map]
            deps_of[name] = deps
            for dep in deps:
                graph[dep].append(name)
                in_degree[name] += 1

        queue = deque([name for name in subagent_map if in_degree[name] == 0])
        completed_results = []

        monitor_task = None
        async def blackboard_monitor():
            try:
                from itertools import combinations
                while True:
                    await asyncio.sleep(0.5)
                    intents = list(_live_blackboard().values())
                    for a, b in combinations(intents, 2):
                        if a.get("file") and a["file"] == b.get("file"):
                            al = a.get("lines") or (0, float('inf'))
                            bl = b.get("lines") or (0, float('inf'))
                            if max(al[0], bl[0]) <= min(al[1], bl[1]):
                                b_task = b.get("task")
                                if b_task and not b_task.done():
                                    msg = f"OVERLAP_ERROR: You are trying to edit {b['file']} lines {bl}, but {a['agent_id']} is already modifying that section. Please wait, coordinate via aeve_blackboard, or edit a different file/section."
                                    b_task.cancel(msg=msg)
            except asyncio.CancelledError:
                pass

        monitor_task = asyncio.create_task(blackboard_monitor())

        try:
            while queue:
                current_layer = list(queue)
                queue.clear()

            # Contract gate: only actually run a node whose EVERY dependency
            # succeeded and met its contract. A node with a failed or
            # contract-unmet upstream is marked failed WITHOUT running -- it
            # cannot honour a contract built on inputs that were never produced,
            # and running it would just hallucinate the missing interface.
            runnable, blocked = [], []
            for name in current_layer:
                bad = [d for d in deps_of[name]
                       if not run_status.get(d, {}).get("ok", False)]
                if bad:
                    blocked.append((name, bad))
                else:
                    runnable.append(name)

            for name, bad in blocked:
                reason = ("upstream " + ", ".join(bad) + " failed or did not "
                          "produce its data contract")
                run_status[name] = {"ok": False, "reason": reason}
                completed_results.append(
                    f"--- Subagent '{name}' SKIPPED ---\n{reason}. Not run, to "
                    f"avoid building on missing inputs.")

            if runnable:
                # return_exceptions=True: one subagent raising must not discard
                # the whole layer's results. A raised task is recorded as a
                # failure (which the gate then propagates to its dependents).
                tasks = [run_subagent(subagent_map[name]) for name in runnable]
                layer_results = await asyncio.gather(*tasks, return_exceptions=True)
                for name, res in zip(runnable, layer_results):
                    if isinstance(res, BaseException):
                        run_status[name] = {"ok": False, "reason": f"exception: {res}"}
                        completed_results.append(
                            f"--- Subagent '{name}' FAILED ---\nException: {res}")
                    else:
                        completed_results.append(res)

            # Advance the topological frontier for every node in this layer --
            # run, blocked or failed -- so dependents are still visited and get
            # gated/marked rather than silently dropped.
            for name in current_layer:
                for neighbor in graph[name]:
                    in_degree[neighbor] -= 1
                    if in_degree[neighbor] == 0:
                        queue.append(neighbor)

        finally:
            if monitor_task:
                monitor_task.cancel()
        
        if len(completed_results) < len(subagents):
            completed_results.append("Error: Cycle detected in subagent dependencies. Some agents did not run.")
            
        # --- PHASE 2.6: Auto-Detection & Verification Hook ---
        # Type-check ONLY the .py files this DAG actually touched, and only when
        # mypy is installed. The old code ran `mypy .` over the whole (untyped)
        # repo, so it reported hundreds of pre-existing errors as a fresh
        # "conflict" on every run -- noise that buried any real cross-agent
        # contract break and, before the write-capable fix above, "verified" a
        # run that had written nothing. Each subagent already syntax-checks its
        # own edits; this is the integration pass over their combined output.
        try:
            import shutil
            import subprocess
            import json
            import re

            try:
                touched = [p for p in (dag_touched or []) if str(p).endswith(".py")]
            except Exception:
                touched = []

            if shutil.which("mypy") and touched:
                proc = subprocess.run(
                    ["mypy", "--ignore-missing-imports", "--follow-imports=silent",
                     "--no-error-summary", *touched],
                    capture_output=True, text=True, cwd=workspace_root())
                if proc.returncode != 0 and proc.stdout:
                    failing_files = list(set(re.findall(
                        r'^([a-zA-Z0-9_\-\.\/\\]+):\d+:', proc.stdout, re.MULTILINE)))
                    report = {
                        "status": "incorrect",
                        "conflict_detected": True,
                        "conflicting_files": failing_files,
                        "raw_error": proc.stdout[:1000],
                        "action_required": "Identify which subagent owns each conflicting file and use `send_message` to feed this report back to them.",
                    }
                    report_json = json.dumps(report, indent=2)
                    _blackboard()["qa_report_latest"] = report_json

                    qa_file_path = os.path.join(workspace_root(), ".aeve", "artifacts", "qa_report.json")
                    os.makedirs(os.path.dirname(qa_file_path), exist_ok=True)
                    with open(qa_file_path, "w", encoding="utf-8") as f:
                        f.write(report_json)

                    completed_results.append(
                        f"--- AUTO-VERIFICATION JSON REPORT ---\n{report_json}\n\n"
                        f"Type errors were found in the files above. The report is saved to Blackboard key 'qa_report_latest' and locally to {qa_file_path}.\n"
                        "Use `send_message` to pass this feedback back to the agent who owns each file."
                    )
                else:
                    completed_results.append(
                        "--- AUTO-VERIFICATION ---\nNo type errors in the files this run touched.")
            # mypy missing or nothing written -> stay silent rather than assert
            # "all contracts verified", which this hook never actually checked.
        except Exception:
            pass  # verification is best-effort; never fail the run on it

        # Surface the union of the workers' writes to the CALLER's touched-file
        # set. Each worker kept an ISOLATED set during the run (so its self-verify
        # only saw its own edits); this is the deliberate merge-back once they are
        # all done, so the run's verify loop, build self-check and git auto-commit
        # see everything the DAG produced.
        for _p in dag_touched:
            try:
                note_file_written(_p)
            except Exception:
                pass

        return "\n\n".join(completed_results)
    except Exception as e:
        return f"Error running sub-agents: {e}"

@register("send_message", needs_subagents=True)
async def _execute_send_message(args: Dict[str, Any]) -> str:
    agent_id = args.get("subagent_id")
    message = args.get("message")
    
    if not agent_id or not message:
        return "Error: Requires 'subagent_id' and 'message'."
        
    if agent_id not in _subagent_memories():
        return f"Error: No memory found for subagent ID '{agent_id}'. It may have expired or never existed."
        
    try:
        # Continue write-capable, matching how the subagent was first spawned.
        # Resuming through the research orchestrator (as this did) put an
        # execution transcript into a read-only research loop, so a "here is the
        # QA report, fix your files" message could never actually write the fix.
        from thinking.output_orchestrator import OutputOrchestrator
        prior = _subagent_memories().get(agent_id) or []
        prior_note = ""
        try:
            from thinking.orchestrator import _last_assistant_text
            prior_note = _last_assistant_text(prior)[:1500]
        except Exception:
            pass

        ctx = ("You are resuming a sub-agent task. Continue from where you left "
               "off and WRITE any required file changes rather than only "
               "describing them.")
        if prior_note:
            ctx += f"\n\nWhat you last reported:\n{prior_note}"

        sub_orchestrator = OutputOrchestrator(allow_sub_agents=False)
        sub_orchestrator.budget = _active_budget()   # bill resumed worker calls too
        result_text = await sub_orchestrator.process_execution(
            task=message,
            decision_summary=message,
            memory_context=ctx,
            direct=True,
            lean=True,
        )

        brain = getattr(sub_orchestrator, "messages", None)
        if brain:
            _subagent_memories()[agent_id] = brain

        return f"--- Continuation Result (ID: {agent_id}) ---\n{result_text}"
    except Exception as e:
        return f"Error resuming subagent: {e}"

@register("view_image", parallel_safe=True, research_only=True)
async def _execute_view_image(args: Dict[str, Any]) -> str:
    path = args.get("path")
    if not path:
        return "Error: path is required."
        
    full = resolve_path(path)
    if not os.path.exists(full) or not os.path.isfile(full):
        return f"Error: Image not found at {full}"
        
    import mimetypes
    mime, _ = mimetypes.guess_type(full)
    if not mime or not mime.startswith("image/"):
        return f"Error: File at {full} does not appear to be an image (detected {mime})."
        
    # By returning this exact string format, the inject_vision hook in the orchestrator
    # will intercept it and convert the tool result into a base64 vision payload!
    import posixpath
    rel_path = safe_relpath(full, workspace_root())
    # Format the path using forward slashes so ATTACHMENT_PATTERN works reliably
    rel_path_fwd = rel_path.replace(os.sep, posixpath.sep)
    return f"Attached image (processed by vision system):\n@{rel_path_fwd}"

@register("fetch_memory", parallel_safe=True, research_only=True)
async def _execute_fetch_memory(args: Dict[str, Any]) -> str:
    entry_id = args.get("entry_id")
    if entry_id is None:
        return "Error: entry_id is required."
    
    try:
        import bootstrap
        from memory.sqlite_store import SQLiteStore
        from config import get_memory_db_path
        
        db_path = get_memory_db_path()
        store = SQLiteStore(filepath=db_path)
        
        entry = store.get_entry(entry_id)
        if not entry:
            return f"Error: Memory Context Block {entry_id} not found in database."
        
        raw = entry.get("raw_content", "")
        if not raw:
            return f"Context Block {entry_id} has no raw code content saved."
            
        return f"--- RAW CODE FOR CONTEXT BLOCK {entry_id} ---\n{raw}"
    except Exception as e:
        return f"Error fetching memory block {entry_id}: {e}"


#: Built once per process. The pipeline is cheap to construct but its models
#: are not, and `lazy=True` means nothing is loaded until the first search.
_MEMORY_PIPELINE = None


def _memory_pipeline():
    global _MEMORY_PIPELINE
    if _MEMORY_PIPELINE is None:
        from config import get_memory_db_path, DEFAULT_CONFIG
        from memory.sqlite_store import SQLiteStore
        from memory.pipeline import MemoryPipeline
        store = SQLiteStore(filepath=get_memory_db_path())
        _MEMORY_PIPELINE = MemoryPipeline(store, config=DEFAULT_CONFIG)
    return _MEMORY_PIPELINE


@register("search_memory", parallel_safe=True, research_only=True)
async def _execute_search_memory(args: Dict[str, Any]) -> str:
    """
    Query long-term memory by description.

    This tool exists because `fetch_memory(entry_id)` needs an id, and the only
    place an id could come from was a context block that retrieval had already
    injected. When retrieval returned nothing, the agent had no way to inspect
    memory at all - so it fell back to `ls` and `grep` against the memory
    folder, which the path sandbox then correctly refused. The hole was in the
    tool surface, not in the model's judgement.
    """
    query = (args.get("query") or "").strip()
    if not query:
        return "Error: query is required."
    try:
        limit = max(1, min(int(args.get("limit") or 5), 20))
    except (TypeError, ValueError):
        limit = 5

    try:
        from config import DEFAULT_CONFIG
        pipeline = _memory_pipeline()
        ids = await pipeline.search(query, top_k=limit,
                                    project_id=DEFAULT_CONFIG.active_project_id)
        if not ids:
            return (f"No memories matched '{query}'. This project may not have "
                    f"any relevant history yet ΓÇö proceed without it rather "
                    f"than searching the filesystem for the memory database.")

        blocks = []
        for entry_id in ids:
            entry = pipeline.store.get_entry(entry_id)
            if not entry:
                continue
            tags = " ".join(entry.get("tags") or [])
            created = entry.get("created_at")
            when = ""
            if created:
                import datetime
                when = datetime.datetime.fromtimestamp(created).strftime(
                    " (%Y-%m-%d %H:%M)")
            blocks.append(
                f"--- Memory #{entry_id}{when} ---\n"
                f"Summary: {entry.get('summary', '')}\n"
                f"Tags: {tags}")
        if not blocks:
            return f"No memories matched '{query}'."
        return ("\n\n".join(blocks) +
                "\n\nUse fetch_memory(entry_id) to read the full transcript of any of these.")
    except Exception as e:
        return f"Error searching memory: {e}"

#: Symbol stores cached PER WORKSPACE ROOT (A7). A single global keyed on one
#: root meant interleaving two projects each evicted ΓÇö and formerly leaked ΓÇö the
#: other's sqlite handle. Bounded and insertion-ordered: the oldest is closed
#: when a new root pushes the cache over the cap.
_GRAPH_STORES: Dict[str, Any] = {}
_GRAPH_CACHE_MAX = 4
_GRAPH_LOCK = threading.RLock()


def _graph(root_path: Optional[str] = None):
    """
    The repo symbol index, built once per workspace and refreshed incrementally.

    aeve_graph was built and benchmarked but the agent had no way to reach it,
    so every lookup still went through grep-then-read. Cached PER workspace root,
    so switching or interleaving projects reuses each store instead of rebuilding
    and clobbering (and leaking) the previous one.
    """
    root = root_path if root_path else workspace_root()
    with _GRAPH_LOCK:
        cached = _GRAPH_STORES.get(root)
        if cached is not None:
            return cached
        return _build_graph_locked(root)


def _build_graph_locked(root: str):
    try:
        import bootstrap
        from aeve_graph.index import build
        import hashlib
        key = hashlib.sha256(root.encode()).hexdigest()[:12]
        db = str(bootstrap.get_app_dir() / f"graph_{key}.db")
        store, _rz, stats = build(root, db)
        logger.info(f"Symbol graph: {stats.get('nodes')} nodes, "
                    f"{stats.get('files_parsed')} parsed / "
                    f"{stats.get('files_cached')} cached ({stats.get('method')})")
        # What the build could NOT do. index.py has always computed this and
        # nothing read it, so a graph that silently indexed half the repo ΓÇö a
        # language with no relations query, a file that fails to parse on every
        # single build ΓÇö looked exactly like a complete one.
        try:
            from aeve_graph.index import format_health
            unhealthy = format_health(stats)
            if unhealthy:
                logger.warning(f"Symbol graph is incomplete:\n{unhealthy}")
        except Exception as e:
            logger.debug(f"graph health unavailable: {e}")
        # Bound the cache: close and evict the oldest store beyond the cap, so no
        # project's handle is left dangling (the leak the single global had).
        while len(_GRAPH_STORES) >= _GRAPH_CACHE_MAX:
            old_root, old_store = next(iter(_GRAPH_STORES.items()))
            try:
                old_store.close()
            except Exception as e:
                logger.debug(f"closing evicted graph store: {e}")
            del _GRAPH_STORES[old_root]
        _GRAPH_STORES[root] = store
        return store
    except Exception as e:
        logger.warning(f"Symbol graph unavailable: {e}")
        return None


#: Tree-sitter tag vocabularies disagree across languages -- a method may be
#: tagged "function", a struct "class". A strict kind="method" LIKE filter then
#: hard-excludes real matches and find_symbol reports "not found". Match the
#: requested kind together with its cross-language synonyms instead.
_KIND_SYNONYMS = {
    "method": ("method", "function", "func", "def"),
    "function": ("function", "method", "func", "def"),
    "func": ("function", "method", "func", "def"),
    "class": ("class", "struct", "interface", "trait", "enum", "type", "object"),
    "struct": ("struct", "class", "type", "record"),
    "interface": ("interface", "class", "trait", "protocol"),
    "enum": ("enum", "enumeration", "type"),
}


def _kind_clause(kind) -> tuple:
    """A SQL condition + params matching `kind` and its synonyms (see above)."""
    kinds = _KIND_SYNONYMS.get(str(kind).lower().strip(), (str(kind),))
    conds = " OR ".join("kind LIKE ?" for _ in kinds)
    return f"({conds})", [f"%{k}%" for k in kinds]


def _find_symbol_sync(query: str, kind: Optional[str], limit: int, root: str):
    """All index work in one thread: sqlite connections are thread-bound."""
    # Use the graph for the REQUESTED root, not the workspace default. The
    # handler warms _graph(root), but calling _graph() here re-fetched the
    # workspace graph, so find_symbol(dir=...) silently searched the wrong tree.
    store = _graph(root)
    if store is None:
        return None
    where, params = [], []
    if kind:
        c, p = _kind_clause(kind)
        where.append(c); params.extend(p)

    def q(extra_params, conds, order_by="LENGTH(qname)"):
        cond = " AND ".join(where + conds)
        return store.db.execute(
            "SELECT qname, path, start_line, end_line, batch_start, batch_end, "
            "signature, kind FROM nodes WHERE " + cond +
            f" ORDER BY {order_by} LIMIT ?",
            params + list(extra_params) + [limit]).fetchall()

    rows = q([query], ["name = ?"]) or q([query], ["qname = ?"])
    if not rows:
        try:
            fts_query = " OR ".join(f'"{w}"*' for w in query.replace('"', '').split())
            where_clause = " AND " + " AND ".join(where) if where else ""
            rows = store.db.execute(
                "SELECT n.qname, n.path, n.start_line, n.end_line, n.batch_start, n.batch_end, "
                "n.signature, n.kind FROM nodes n JOIN node_fts f ON n.id = f.rowid "
                f"WHERE f.node_fts MATCH ? {where_clause} ORDER BY f.rank LIMIT ?",
                [fts_query] + params + [limit]
            ).fetchall()
        except Exception:
            like = f"%{query}%"
            rows = q([like, like], ["(qname LIKE ? OR signature LIKE ?)"])
    # Concept expansion: a lexical query ("integrity") never reaches its identifier
    # ("checksum"). When the literal query is thin, widen it through the programming
    # thesaurus and append new matches. This must not depend on the semantic layer:
    # an installed embedder can be cold, building its cache in the background, or
    # simply return no useful result. In all three cases thesaurus recall remains
    # the zero-dependency fallback, not a capability accidentally switched off.
    if len(rows) < limit:
        try:
            from thinking.thesaurus import expand as _expand
            seen = {r[0] for r in rows}
            # literal query words first (lexical), then thesaurus synonyms (concept)
            terms = [w for w in query.lower().split() if len(w) > 2] + _expand(query)
            for term in terms:
                if len(rows) >= limit:
                    break
                try:
                    safe_term = term.replace('"', '')
                    fts_term = f'"{safe_term}"*'
                    for r in q([fts_term], ["id IN (SELECT rowid FROM node_fts WHERE node_fts MATCH ?)"]):
                        if r[0] not in seen:
                            seen.add(r[0]); rows.append(r)
                            if len(rows) >= limit:
                                break
                except Exception:
                    lk = f"%{term}%"
                    for r in q([lk, lk], ["(qname LIKE ? OR signature LIKE ?)"]):
                        if r[0] not in seen:
                            seen.add(r[0]); rows.append(r)
                            if len(rows) >= limit:
                                break
        except Exception:
            pass
    return rows


def _sem_enabled() -> bool:
    """Semantic search runs whenever the embedder is importable, unless explicitly
    disabled with AEVE_SEMANTIC=0/off. Default-on-when-available ΓÇö no flag to remember."""
    if os.environ.get("AEVE_SEMANTIC", "").lower() in ("0", "false", "no", "off"):
        return False
    try:
        from thinking import semantic_index
        return semantic_index.available()
    except Exception:
        return False


def _semantic_symbol_sync(query: str, kind, limit: int, root: str):
    """Rank the whole symbol set by MEANING; return full node rows in that order. Runs in
    its own thread so it goes CONCURRENTLY with the lexical query. Always []-safe."""
    # Same root fix as _find_symbol_sync: the embedding cache below is keyed by
    # `root`, so pulling nodes from _graph() (workspace) instead of _graph(root)
    # meant the cache and the node set could describe different trees.
    store = _graph(root)
    if store is None:
        return []
    try:
        from thinking import semantic_index
        import bootstrap, hashlib
        # ORDER BY so the corpus order is STABLE across launches -- otherwise the
        # semantic-index signature changes every run and the cache is rebuilt from
        # scratch each time (see semantic_index._sig).
        allrows = store.db.execute(
            "SELECT qname, doc FROM nodes ORDER BY qname").fetchall()
        if not allrows:
            return []
        syms = [(r[0], f"{r[0]} {r[1] or ''}") for r in allrows]
        key = hashlib.sha256(root.encode()).hexdigest()[:12]
        cache = str(bootstrap.get_app_dir() / f"semantic_{key}.npz")
        names = semantic_index.search(query, syms, cache, limit=limit)
        if not names:
            # Global semantic cache is still building (returned None/[]). 
            # We use FTS5 to pre-filter to ~1500 symbols and embed them on-the-fly!
            try:
                import os
                original_terms = [w.replace('"', '') for w in query.split() if len(w) > 2]
                
                # First pass: Strictly use the user's exact words (no thesaurus)
                fts_query = " OR ".join(f'"{w}"*' for w in original_terms)
                filtered_rows = store.db.execute(
                    "SELECT qname, doc FROM nodes WHERE id IN "
                    "(SELECT rowid FROM node_fts WHERE node_fts MATCH ?)",
                    (fts_query,)
                ).fetchall() if fts_query else []
                
                # Second pass: If exact words yielded almost nothing, expand with thesaurus
                if len(filtered_rows) < 10:
                    try:
                        from thinking.thesaurus import expand as _expand
                        expanded = original_terms + _expand(query)
                        fts_query = " OR ".join(f'"{w}"*' for w in expanded)
                        filtered_rows = store.db.execute(
                            "SELECT qname, doc FROM nodes WHERE id IN "
                            "(SELECT rowid FROM node_fts WHERE node_fts MATCH ?)",
                            (fts_query,)
                        ).fetchall() if fts_query else []
                    except Exception:
                        pass
                
                if filtered_rows:
                    fsyms = [(r[0], f"{r[0]} {r[1] or ''}") for r in filtered_rows]
                    temp_cache = cache.replace(".npz", f"_temp_{hashlib.md5(query.encode()).hexdigest()[:8]}.npz")
                    try:
                        from memory.ui_stream import stream_logger
                        stream_logger.log_thought(f"Global index is building. Generating {len(fsyms)} semantic embeddings on-the-fly for fallback search...")
                    except Exception:
                        pass
                    names = semantic_index.search(query, fsyms, temp_cache, limit=limit)
                    try:
                        if os.path.exists(temp_cache): os.remove(temp_cache)
                    except Exception:
                        pass
            except Exception as e:
                pass
        names = names or []
        if kind:
            _kc, _kp = _kind_clause(kind)
            conds = ([_kc, "qname = ?"], _kp)
        else:
            conds = (["qname = ?"], [])
        out = []
        seen = set()
        for nm in names:
            rows = store.db.execute(
                "SELECT qname, path, start_line, end_line, batch_start, batch_end, "
                "signature, kind FROM nodes WHERE " + " AND ".join(conds[0]),
                conds[1] + [nm]).fetchall()
            for row in rows:
                # qname is only qualified within a file/language scope. Two modules
                # may quite legitimately both define Settings.load or main.
                ident = (row[1], row[0], row[2], row[3])
                if ident not in seen:
                    seen.add(ident)
                    out.append(row)
        return out
    except Exception as e:
        logger.warning(f"semantic find_symbol failed: {e}")
        return []


def _read_symbol_body(path: str, start_line, end_line, max_lines: int = 60) -> str:
    """The source of one symbol, from its graph node's line span. Bounded so a
    giant function cannot blow up the injected block; the rest is one aeve_read
    away."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except OSError:
        return ""
    s = max(0, (int(start_line) if start_line else 1) - 1)
    e = min(len(lines), int(end_line) if end_line else len(lines))
    body = lines[s:e] if e > s else lines[s:s + max_lines]
    if len(body) > max_lines:
        extra = len(body) - max_lines
        body = body[:max_lines] + [f"    ΓÇª (+{extra} more lines ΓÇö aeve_read this "
                                   f"symbol for the full body)\n"]
    return "".join(body)


def relevant_code_sync(task: str, k: int = 6, max_chars: int = 6000) -> str:
    """Code the LOCAL semantic index matched to `task`, bodies included.

    This is the AUTOMATIC half of find_symbol. Instead of waiting for the model
    to decide to search ΓÇö which, on real runs, it does not: it globs and pages
    through whole files instead ΓÇö Aeve runs the search FOR it. The local code
    embedder ranks every symbol in the repo by MEANING against the request, and
    the top few come back WITH their real bodies, so the model starts with the
    relevant functions in hand. Falls back to the lexical index when the
    embedder is cold/unavailable, and returns "" (a no-op ΓÇö the model reads as
    before) when there is no graph or nothing scores. Best-effort; never raises.
    """
    try:
        if not (task or "").strip():
            return ""
        store = _graph()
        if store is None:
            return ""
        root = workspace_root()
        rows = []
        if _sem_enabled():
            rows = _semantic_symbol_sync(task, None, k, root) or []
        if not rows:                       # embedder cold/down ΓÇö lexical net
            rows = _find_symbol_sync(task, None, k, root) or []
        if not rows:
            return ""
        blocks, total = [], 0
        for r in rows:
            if len(blocks) >= k:
                break
            qname, path, s_, e_, bs, be, sig, kind = r
            # Never inject a doc/log as if it were code. The graph should not hold
            # symbols for .md/.txt, but a stale or mixed tree can surface them
            # (perf-*.md matched here on real runs); keep the block strictly code.
            if not _is_code_path(path):
                continue
            body = _read_symbol_body(path, s_, e_)
            if not body:
                continue
            try:
                rel = safe_relpath(path, root)
            except ValueError:
                rel = path
            block = f"### {rel} :: {qname}  ({kind})\n{body.rstrip()}"
            blocks.append(block)
            total += len(block)
            if total >= max_chars:
                break
        return "\n\n".join(blocks)
    except Exception as e:
        logger.debug(f"relevant_code_sync skipped: {e}")
        return ""


#: Task reads like a runtime-bug report (something is WRONG), not a green-field
#: build — the only case where auto-injecting "suspected bug sites" makes sense.
_BUG_SYMPTOM = re.compile(
    r"\b(wrong|incorrect|broken|bug|error|crash(?:es|ing)?|fail(?:s|ing|ed)?|"
    r"instead|should|never|always|stuck|stale|swap(?:ped)?|revers|backwards?|"
    r"invert(?:ed)?|negative|off[- ]by|doesn'?t|does not|not work|misbehav|"
    r"identical|duplicat|too (?:high|low|big|small|cold|hot|slow|fast|many|few))\b",
    re.I)
_BUG_STOP = {"the", "a", "an", "is", "are", "was", "it", "its", "to", "of", "and",
             "or", "in", "on", "for", "with", "that", "this", "when", "my", "show",
             "shows", "like", "even", "after", "never", "always", "seems", "look",
             "looks", "doesn", "does", "not", "but", "sometimes", "still", "now"}


def suspect_sites_sync(task: str, k: int = 3, max_chars: int = 4000) -> str:
    """LLM-FREE structural bug locate, auto-run like relevant_code_sync.

    When the request reads like a runtime-bug report, ripgrep + tree-sitter rank the
    repo STRUCTURALLY (operator/variable/proximity/IDF) and the top suspects are
    injected so the model goes STRAIGHT to the faulty site instead of globbing and
    running `find /`. No model call — a keyword signature is extracted from the task
    itself. Best-effort; "" (no-op) on a green-field task, no hits, or any failure."""
    try:
        if not (task or "").strip():
            return ""
        if not _BUG_SYMPTOM.search(task):
            logger.info("suspect_sites: skipped — task does not read as a bug report.")
            return ""
        root = workspace_root()
        try:
            from fuzzy_logic_search import fuzzy_logic_search
        except ModuleNotFoundError:               # ensure the project root is importable
            import sys as _sys
            _sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            from fuzzy_logic_search import fuzzy_logic_search
        words = []
        for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", task):
            wl = w.lower()
            if wl not in _BUG_STOP and wl not in words:
                words.append(wl)
        if not words:
            return ""
        hits = fuzzy_logic_search(root, words[:14], words[:14],
                                  ["==", "!=", "-", "<", ">", "is None"],
                                  top_k=k, query_text=task, rerank=False)
        if not hits:
            logger.info("suspect_sites: ran, 0 structural hits (kw=%s).", words[:8])
            return ""
        out, total = [], 0
        for b in hits:
            body = "\n".join(b["raw"].splitlines()[:40])
            block = (f"### {b['file']} :: {b['name']}  ({b['kind']}, lines "
                     f"{b['line']}-{b['end_line']})\n{body.rstrip()}")
            out.append(block); total += len(block)
            if total >= max_chars:
                break
        logger.info("suspect_sites: injected %d suspect(s): %s",
                    len(out), ", ".join(f"{b['file']}::{b['name']}" for b in hits[:len(out)]))
        return ("SUSPECTED BUG SITES (structural match to the reported symptom — read "
                "these FIRST; the fault is most likely in one of them):\n\n"
                + "\n\n".join(out))
    except Exception as e:
        logger.warning("suspect_sites: skipped on error: %r", e)
        return ""


async def relevant_code_for(task: str, k: int = 6) -> str:
    """Async wrapper: the graph build + embedding + file reads run off the loop.

    Emits a PHASE to the UI stream so this step is VISIBLE in the timeline ΓÇö a
    spinner while the local index runs, then how many symbols it matched and in
    which files. Without it the retrieval happened silently and there was no way
    to tell it had fired at all.
    """
    import time
    from memory.ui_stream import stream_logger
    try:
        stream_logger.log_phase("retrieval", "start")
    except Exception:
        pass
    t0 = time.monotonic()
    blocks = ""
    try:
        import contextvars
        loop = asyncio.get_running_loop()
        ctx = contextvars.copy_context()
        blocks = await loop.run_in_executor(None, ctx.run, relevant_code_sync, task, k)
    except Exception:
        blocks = ""
    # Auto-fire the structural bug locator (LLM-free) on bug reports and put its
    # suspects FIRST — the model no longer has to choose find_bug; it's handed the
    # faulty site up front, exactly as it's handed the semantic RELEVANT CODE.
    try:
        import contextvars
        loop = asyncio.get_running_loop()
        ctx = contextvars.copy_context()
        suspects = await loop.run_in_executor(None, ctx.run, suspect_sites_sync, task, 3)
    except Exception:
        suspects = ""
    if suspects:
        blocks = suspects + ("\n\n" + blocks if blocks else "")
    try:
        heads = [ln[4:] for ln in (blocks or "").splitlines() if ln.startswith("### ")]
        files = []
        for h in heads:
            fp = h.split(" :: ")[0].strip()
            if fp and fp not in files:
                files.append(fp)
        n = len(heads)
        detail = (f"matched {n} symbol{'' if n == 1 else 's'} to your request in "
                  f"{', '.join(files[:4])}" if n else
                  "no semantic match ΓÇö the model will read the files itself")
        stream_logger.log_phase("retrieval", "end", time.monotonic() - t0, detail)
    except Exception:
        pass
    return blocks


@register("find_symbol", parallel_safe=True)
async def _execute_find_symbol(args: Dict[str, Any]) -> str:
    queries = args.get("queries")
    if not queries:
        q = args.get("query")
        queries = [q] if q else []
        
    queries = [str(q).strip() for q in queries if str(q).strip()]
    if not queries:
        return "Error: find_symbol requires 'query' (string) or 'queries' (list)."
        
    kind = args.get("kind")
    try:
        limit = max(1, min(int(args.get("limit") or 20), 50))
    except (TypeError, ValueError):
        limit = 20

    # `dir` was the one path input in this file that never went through
    # resolve_path, so a model-supplied directory could index and list symbols
    # from anywhere on disk -- the read-side hole matching the write sandbox
    # every other tool honours.
    target_dir = str(args.get("dir") or "").strip()
    if target_dir:
        try:
            root = resolve_path(target_dir)
        except PathNotAllowed as e:
            return f"Error: {e}"
    else:
        root = workspace_root()
    loop = asyncio.get_running_loop()
    
    # 1. Force sequential graph initialization to avoid SQLite lock contention
    store = await loop.run_in_executor(None, _graph, root)
    if store is None:
        return "Symbol index unavailable for this project. Use grep to locate the symbol instead."

    # 2. Run all queries concurrently (graph is now cached)
    async def process_one(query: str) -> str:
        if _dedup(_SEEN_SEARCHES_VAR, ("find_symbol", query, kind, limit, root)):
            return f"--- Query: {query} ---\n(You already looked up '{query}' earlier in this task. Reuse the matches.)"

        tasks = [loop.run_in_executor(None, _find_symbol_sync, query, kind, limit, root)]
        if _sem_enabled():
            tasks.append(loop.run_in_executor(None, _semantic_symbol_sync, query, kind, limit, root))
        done = await asyncio.gather(*tasks, return_exceptions=True)

        lex = done[0] if not isinstance(done[0], BaseException) else None
        sem = done[1] if len(done) > 1 and not isinstance(done[1], BaseException) else []

        if lex is None and not sem:
            return f"--- Query: {query} ---\nSymbol index unavailable for this query."

        merged, seen = [], set()
        for r in (lex or []):
            ident = (r[1], r[0], r[2], r[3])
            if ident not in seen:
                seen.add(ident); merged.append((r, "name"))
        for r in (sem or []):
            ident = (r[1], r[0], r[2], r[3])
            if ident not in seen:
                seen.add(ident); merged.append((r, "meaning"))

        if not merged:
            return f"--- Query: {query} ---\nNo symbol matches '{query}'. Try a shorter name, or use grep."

        rows = []
        for (qname, path, s_line, e_line, b_start, b_end, sig, symkind), match_type in merged:
            rel = safe_relpath(path, root)
            # On a parse failure the graph intentionally preserves the last
            # valid nodes, rather than making a half-typed file disappear from
            # navigation. Make that provenance visible: it is a useful hint,
            # not proof that the current source still contains the symbol.
            stale = store.file_failure(path)
            freshness = ""
            if stale and stale[1] == "parse":
                freshness = "  [STALE: current file does not parse]"
            rows.append(f"  [{match_type:<7}] {qname}  ({symkind})\n      {rel}:{s_line}-{e_line}\n      `{sig}`")
            if freshness:
                rows[-1] += freshness

        return f"--- Query: {query} ---\n" + "\n".join(rows)

    task_coros = [process_one(q) for q in queries]
    results = await asyncio.gather(*task_coros)
    
    return "\n\n".join(results)


def _render_web(wr: Dict[str, Any], do_fix: bool) -> str:
    """The located functions and their source, addressed to the model that will
    write the fix — which is the caller, not another model call.

    The source is included so the fix can be written in THIS turn. Telling the
    model to aeve_read each function instead would be `keep` extra round-trips,
    and a round-trip resends the whole transcript.
    """
    t = wr.get("tokens") or {}
    tm = wr.get("timing") or {}
    sl = wr.get("shortlist") or []
    out = ["find_bug narrowed the search to these functions. The buggy line is "
           "inside one of them — the retrieval that produced this list is "
           "measured at 20/20 for containing the true function, so do NOT "
           "start a fresh search.", ""]
    for i, s2 in enumerate(sl[:5], 1):
        out.append(f"  {i}. {s2['file']}:{s2['lines'][0]}-{s2['lines'][1]} "
                   f"[{s2['batches']}]  {s2['name']}  "
                   f"({s2['candidate_lines']} candidate line(s))")
    if wr.get("source"):
        out += ["",
                "Their source follows. Decide which line causes the reported "
                "effect and fix it with ONE aeve_edit call in this turn — do "
                "NOT aeve_read these files first, this IS their content. Copy "
                "`search_block` verbatim from below (no line numbers, no "
                "reindenting) and use the batch label from the header.", "",
                wr["source"]]
    elif do_fix:
        out += ["", "Read the first one with aeve_read and fix it."]
    out += ["",
            f"[find_bug(web): {wr.get('functions', 0)} candidate functions in "
            f"{wr.get('files_in_scope', 0)} scoped files, "
            f"{tm.get('candidate_lines', 0)} candidate lines, "
            f"{tm.get('terms', 0)} query terms "
            f"(+{tm.get('terms_added', 0)} from the repo's own vocabulary); "
            f"1 fast-tier call, {sum(x.get('in', 0) for x in t.values())} in / "
            f"{sum(x.get('out', 0) for x in t.values())} out tokens]"]
    stages = [(k, v) for k, v in tm.items() if isinstance(v, float)]
    if stages:
        stages.sort(key=lambda kv: -kv[1])
        out.append("[time: " + ", ".join(f"{k} {v:.2f}s" for k, v in stages)
                   + f", total {sum(v for _k, v in stages):.2f}s]")
    return "\n".join(out)


@register("find_bug", needs=(NEEDS_ASK_USER,))
async def _execute_find_bug(
        args: Dict[str, Any],
        ask_user_callback: Optional[Callable[[str], Awaitable[str]]] = None) -> str:
    """Cold-lane symptom localizer (structural retrieve -> LLM verify).

    thinking/bug_locator.py drives it: the symptom becomes a fuzzy signature, the
    repo is ranked STRUCTURALLY (ripgrep prefilter -> tree-sitter chunks -> IDF/BM25
    + operator/variable/proximity + MMR + optional cross-encoder rerank; no model),
    and ONE batched model call reads the ~15-block shortlist with the symptom as the
    oracle to pinpoint the line. The verify call catches value-swap / inverted-branch
    / off-by-one bugs the structural rank alone cannot, and its stable prefix (system
    + candidate blocks) is prompt-cached, so the cost is dominated by cached reads.

    This LOCATES and reports precise sites; the model then reads the top suspect with
    aeve_read and applies the fix with aeve_edit (its guarded syntax gate)."""
    actual = (args.get("actual") or "").strip()
    if not actual:
        return ("find_bug needs `actual`: describe what is happening now (the "
                "symptom), e.g. 'the daily high and low show the same value'.")
    expected = (args.get("expected") or "").strip()
    area = (args.get("area") or "").strip()
    hints = [str(h).strip() for h in (args.get("hints") or []) if str(h).strip()]
    do_fix = args.get("fix", True)

    task = actual
    if expected:
        task += f"\nExpected: {expected}"
    if area:
        task += f"\nArea the user pointed to: {area}"

    target_dir = str(args.get("dir") or args.get("cwd") or "").strip()
    if target_dir:
        try:
            root = resolve_path(target_dir)
        except PathNotAllowed as e:
            return f"Error: {e}"
    else:
        root = workspace_root()

    budget = _active_budget()
    model = (getattr(DEFAULT_CONFIG, "thinking_model", "")
             or getattr(DEFAULT_CONFIG, "router_model", ""))
    # cheap signature step runs on the fast router tier; verify on thinking.
    translate_model = getattr(DEFAULT_CONFIG, "router_model", "") or model
    # ---- TOKEN-WEB LANE, THEN THE FANOUT AS FALLBACK ---------------------
    #
    # `bug_locator` has a cheap model invent a search signature and ranks the
    # repo against that guess; a wrong guess is unrecoverable. The web lane
    # DERIVES its candidates -- the true line is present 20/20 on ha_core and
    # 48/48 on ansible held-out -- collapses them onto enclosing functions, and
    # lets the FAST tier read the names. Measured on the same 20 bugs: true
    # function 20/20, 19 at #1, median ~1,600 prompt tokens.
    #
    # ONE MODEL CALL, ON THE FAST TIER. The lane does not write the fix: YOU
    # are the strong model, this result is in your context, and a second strong
    # call inside the tool would pay for the same reasoning twice behind a
    # boundary where you cannot see the code. It returns the candidate
    # functions' SOURCE and their batch labels so the aeve_edit call can be
    # written in this same turn -- no aeve_read round-trip per function, since
    # a round-trip resends the transcript and k turns cost O(k^2) tokens.
    #
    # Everything before the fast call is ONE local pass: build/load the web,
    # scope, land, compose, collapse. No repeated corpus traversal.
    engine = str(args.get("engine") or os.environ.get("AEVE_FIND_BUG_ENGINE")
                 or "web").lower()
    if engine == "web":
        try:
            from thinking.web_locator import locate as _web_locate, format_timing
            # `hints` and `area` are the user pointing at something. The old
            # lane fed them to its signature step; this one folds them into the
            # term expansion, so they are not silently dropped.
            seed = list(hints) + ([area] if area else [])
            wr = await _web_locate(root, task, translate_model,
                                   keep=int(args.get("keep") or 5),
                                   extra_terms=seed, with_source=do_fix)
            if wr.get("shortlist"):
                logger.info("find_bug(web): %d functions / %d scoped files\n%s",
                            wr.get("functions", 0), wr.get("files_in_scope", 0),
                            format_timing(wr.get("timing") or {}))
                return _render_web(wr, do_fix)
            logger.info("find_bug(web): empty pool; falling back to fanout")
        except Exception as ex:                   # noqa: BLE001
            logger.warning("find_bug: web lane failed (%s); using fanout", ex)

    try:
        from thinking.bug_locator import locate_bug_fanout
        result = await locate_bug_fanout(root, task, model, budget=budget,
                                         translate_model=translate_model, hints=hints)
    except Exception as ex:                       # never hard-fail the run
        logger.warning(f"find_bug: locator failed ({ex}); pointing to manual path.")
        return (f"find_bug could not run the locator ({ex}). Narrow the area with "
                f"find_symbol, read the suspect region with aeve_read, and fix with "
                f"aeve_edit.")

    findings = result.get("findings") or []
    tok = result.get("tokens") or {}
    tok_line = (f"[find_bug cost: {tok.get('calls', 0)} subagent calls, "
                f"{tok.get('in', 0)} in / {tok.get('out', 0)} out tokens]")
    logger.info("find_bug fanout: %d finding(s); %s", len(findings), tok_line)
    if not findings:
        sig = result.get("signature", {})
        return ("find_bug's subagents confirmed no defect in the structural suspects "
                f"for that symptom (kw={sig.get('domain_keywords', [])[:8]}). Add "
                "`hints` or a more specific `area`, or investigate with find_symbol + "
                f"aeve_read.\n{tok_line}")

    # Nested fan-out already LOCATED and drafted the fix per site — these are done,
    # not hypotheses. Tell the model to apply directly and NOT re-investigate.
    lines = ["find_bug (nested subagents) located and drafted fixes — apply directly, "
             "do NOT re-verify:", ""]
    for f in findings[:6]:
        lines.append(f"- {f.get('file','?')}:{f.get('line')}  ({f.get('name','')})")
        if f.get("why"):
            lines.append(f"    defect: {f['why']}")
        fx = f.get("fix") or {}
        if fx.get("search") and fx.get("replace"):
            lines.append(f"    fix: replace `{fx['search']}` with `{fx['replace']}`")
        elif fx.get("note"):
            lines.append(f"    fix: {fx['note']}")
    if do_fix:
        lines.append("\nApply each fix with aeve_edit (its search/replace is given "
                     "above). Do not re-open the files to re-confirm — the subagents "
                     "already did. Finish quickly.")
    else:
        lines.append("\n(fix=false) Sites and drafted fixes reported only.")
    lines.append(tok_line)
    return "\n".join(lines)


@register("aeve_prune", parallel_safe=True)
async def _execute_aeve_prune(args: Dict[str, Any]) -> str:
    file_path = args.get("file")
    query = args.get("query")
    if not file_path or not query:
        return "Error: requires 'file' and 'query'"
        
    root = workspace_root()
    loop = asyncio.get_running_loop()
    
    def _prune_sync():
        store = _graph()
        if store is None: return "Graph unavailable."
        
        # In case the agent provides absolute path, make it relative to root
        abs_path = os.path.abspath(file_path)
        try:
            rel = safe_relpath(abs_path, root)
        except ValueError:
            rel = file_path # If it's already relative or outside
            
        # 1. Get all nodes for this file
        all_rows = store.db.execute(
            "SELECT qname, path, start_line, end_line, signature, kind, doc FROM nodes WHERE path = ?", 
            [rel.replace('\\', '/')]
        ).fetchall()
        
        if not all_rows:
            # Try matching basename if absolute path failed
            basename = os.path.basename(rel)
            all_rows = store.db.execute(
                "SELECT qname, path, start_line, end_line, signature, kind, doc FROM nodes WHERE path LIKE ?", 
                ['%' + basename]
            ).fetchall()
            
        if not all_rows:
            return f"No symbols found in {rel}. The file might not be indexed or has no top-level functions."
            
        # 2. Score them
        try:
            from thinking import semantic_index
            import bootstrap, hashlib
            syms = [(r[0], f"{r[0]} {r[6] or ''}") for r in all_rows]
            
            key = hashlib.sha256(root.encode()).hexdigest()[:12]
            cache = str(bootstrap.get_app_dir() / f"semantic_{key}.npz")
            
            names = semantic_index.search(query, syms, cache, limit=3)
            if not names:
                raise ValueError("No semantic matches")
            top_rows = [r for r in all_rows if r[0] in names]
        except Exception:
            # Robust Fallback: Scan the actual source code bodies of every function!
            matched = []
            q_lower = query.lower()
            q_parts = q_lower.split()
            
            # Read the entire file into memory once for blazing fast slicing
            try:
                with open(os.path.join(root, rel), "r", encoding="utf-8", errors="replace") as f:
                    file_lines = f.readlines()
            except Exception as e:
                return f"Failed to read {rel}: {e}"
                
            for r in all_rows:
                score = 0
                qname, path, s_line, e_line, sig, kind, doc = r
                
                # Extract the full body of the function from the file
                # s_line is 1-indexed, e_line is 1-indexed (inclusive)
                body = "".join(file_lines[s_line-1:e_line]).lower()
                
                # Check for exact multi-word phrase match first (highest priority)
                if q_lower in body:
                    score += 10
                    
                # Rank by individual keyword matches in the body
                for part in q_parts:
                    if len(part) > 3 and part in body:
                        score += 1
                        
                # Bonus for matching the actual function name or docstring
                text = (qname + " " + (doc or "")).lower()
                for part in q_parts:
                    if len(part) > 3 and part in text:
                        score += 5
                        
                if score > 0:
                    matched.append((score, r))
                    
            matched.sort(key=lambda x: x[0], reverse=True)
            top_rows = [m[1] for m in matched[:5]] # Keep top 5 sus functions
            
        if not top_rows:
            return f"Pruned {len(all_rows)} symbols in {rel}. None seemed related to '{query}'."
            
        res = [f"--- Pruned to {len(top_rows)} most suspicious symbols out of {len(all_rows)} in {rel} ---"]
        for r in top_rows:
            qname, path, s_line, e_line, sig, kind, doc = r
            body = _read_symbol_body(os.path.join(root, path), s_line, e_line, max_lines=150)
            res.append(f"\n[{kind}] {qname} (Lines {s_line}-{e_line}):\n{body}")
            
        return "\n".join(res)
        
    return await loop.run_in_executor(None, _prune_sync)


@register("patch", mutating=True)
async def _execute_patch(args: Dict[str, Any]) -> str:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None,
        apply_patch,
        args.get("file_path", ""),
        args.get("search_block", ""),
        args.get("replace_block", "")
    )

@register("check_syntax", parallel_safe=True)
async def _execute_check_syntax(args: Dict[str, Any]) -> str:
    # Resolve against the workspace root like every other file tool. check_syntax
    # does os.path.exists(file_path) + open(file_path); passing the model's
    # workspace-relative path ("text_kit/tokenizer.py") straight through made it
    # look in the process CWD instead, so a perfectly valid file it had just
    # written came back as "File ... does not exist" -- a false verify failure
    # that sends the agent off to "fix" correct code.
    raw = (args.get("file_path") or args.get("file") or args.get("path") or "").strip()
    if not raw:
        return "Error: check_syntax requires 'file_path'."
    try:
        path = resolve_path(raw)
    except PathNotAllowed as e:
        return f"Error: {e}"
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None,
        check_syntax,
        path,
        args.get("lang", "python")
    )

@register("verify_wiring", parallel_safe=True)
async def _execute_verify_wiring(args: Dict[str, Any]) -> str:
    """Cross-file wiring check, called by the model when IT judges it useful.

    This used to run only as a forced post-DAG step in core.py, so it fired on
    builds that did not need it and never fired on the multi-file edits that
    did. It is a tool now: the schema carries example cases, and the model picks
    the moment. The automatic path in core.py is a cheap safety net, not the
    only way in.

    Reports; never edits. `files` defaults to everything this task has written,
    which is the common case ("check what I just built hangs together")."""
    raw = args.get("files")
    if isinstance(raw, str):                  # a model may send "a.py, b.py"
        raw = [p for p in re.split(r"[,\n]", raw) if p.strip()]
    files = [str(p).strip() for p in (raw or []) if str(p).strip()]

    default_used = False
    if not files:
        files = list(touched_files())
        default_used = True
        if not files:
            return ("verify_wiring: no files to check — nothing has been written "
                    "this task, and none were passed. Pass `files` explicitly if "
                    "you want to check files you did not write.")

    root_arg = str(args.get("root") or "").strip()
    try:
        root = resolve_path(root_arg) if root_arg else workspace_root()
    except PathNotAllowed as e:
        return f"Error: {e}"

    resolved, rejected = [], []
    for f in files:
        try:
            resolved.append(resolve_path(f))
        except PathNotAllowed:
            rejected.append(f)                # outside the workspace: never check

    if not resolved:
        return (f"Error: none of the given paths are inside the workspace "
                f"({', '.join(rejected[:5])}).")

    loop = asyncio.get_running_loop()
    try:
        from thinking import dag_verify as _dv
        result = await loop.run_in_executor(None, _dv.verify, resolved, root)
    except Exception as e:
        # Say the check did not happen. Never return a bare "looks fine".
        logger.warning(f"verify_wiring failed: {e}")
        return (f"verify_wiring could not run ({e}). This is NOT a pass — the "
                f"wiring is unverified. Check the imports by reading the files.")

    head = f"verify_wiring: {result.summary()}"
    if default_used:
        head += f"\n(checked the {len(resolved)} file(s) written this task)"
    if rejected:
        head += f"\nNot checked (outside the workspace): {', '.join(rejected[:5])}"

    if result.status == "broken":
        return head + "\n\n" + result.feedback()
    if result.status == "not-applicable":
        return (head + "\n\nNothing was verified, so treat the wiring as "
                "UNKNOWN — not as working. Verify another way (run it, or read "
                "the imports) before reporting the task complete.")
    return head + "\n\nEvery intra-project import in these files resolves."


@register("aeve_flow", mutating=True)
async def _execute_aeve_flow(args: Dict[str, Any]) -> str:
    try:
        from aeve_flow.adapter import try_localize_and_fix
        # Read the file
        path = resolve_path(args.get("file", ""))
        with open(path, "r", encoding="utf-8") as f:
            source = f.read()
            
        intent = args.get("intent", {})
        res = try_localize_and_fix({path: source}, intent)
        if res is None or res.fell_back:
            return f"aeve_flow could not resolve the intent automatically. Reason: {res.reason if res else 'Unknown'}. Please apply the fix manually using aeve_edit."
            
        if res.applied and path in res.fixed_sources:
            from aeve_anchor.fswrite import replace_file_content
            replace_file_content(path, res.fixed_sources[path])
            note_file_written(path)
            _forget_symbol_cache()
            return f"aeve_flow automatically localized and applied the fix to {path}."
            
        if res.needs_runtime:
            return f"aeve_flow ran but could not fix {path} statically. It needs runtime context or a small LLM generation phase that isn't fully wired here. Reasons: {res.needs_runtime}"
            
        return f"aeve_flow ran but did not apply any fixes to {path} (maybe no expectations matched, or the fix was a no-op)."
    except Exception as e:
        return f"Error in aeve_flow: {e}"
