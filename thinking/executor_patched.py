import functools
import os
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
from thinking.lsp_client import check_syntax
from thinking.patch_tool import apply_patch
from thinking import tool_registry as registry
from thinking.tool_registry import (register, NEEDS_ASK_USER,
                                    NEEDS_READ_ONLY, NEEDS_MCP)
from config import DEFAULT_CONFIG
from memory.ui_stream import stream_logger
from memory.logger import get_logger
            return '\n'.join(lines[:50]) + "\n\n...[Context Manager: Traceback middle truncated for length]...\n\n" + '\n'.join(lines[-150:])
        return raw_output
        
    if tool_name in ["read", "grep"]:
        half = max_chars // 2
        # For a file read, head+tail truncation cuts the MIDDLE out ΓÇö which is
        # what forced the model to page back through a file range by range to
        # recover the part that was dropped. When it does happen (a genuinely
        # huge file, past the raised cap), steer it to the symbol tools instead
        # of paginating.
        hint = ("" if tool_name == "grep" else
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
        
    # Phase 5 Traceback Guard: Bypass LLM summarization for stack traces to preserve exact lines
    is_traceback = "Traceback (most recent call last)" in raw_output or "Error:" in raw_output or "Exception:" in raw_output
    if is_traceback:
        lines = raw_output.split('\n')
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


def set_workspace(root: str) -> None:
    """Bind the tools to a project directory for THIS task's context."""
    real = os.path.realpath(os.path.abspath(root))
    _WORKSPACE_VAR.set((real, PathSandbox([real])))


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


def bind_task_state(bundle_session=None, line_journal=None) -> None:
    """Bind durable caller-owned edit context (used by the stdio MCP server)."""
    _BUNDLE_SESSION_VAR.set(bundle_session)
    _LINE_JOURNAL_VAR.set(line_journal)


def resolve_path(user_path: str) -> str:
    """
    Resolve a model-supplied path inside the workspace.

    Absolute paths are accepted only when they already live inside the project;
    anything else is treated as relative to it. Raises PathNotAllowed on escape,
    symlinks included.
    """
    root = workspace_root()
    if os.path.isabs(user_path) and is_within(root, user_path):
        return os.path.realpath(user_path)
    return str(safe_join(root, user_path))


#: Argument names that carry a filesystem path across the mutating tools.
_PATH_ARG_KEYS = ("file", "file_path", "path", "src", "dest", "destination",
                  "notebook_path", "source", "target")


def _inside_aeve_dir(user_path: str) -> bool:
    try:
        resolved = resolve_path(user_path)
    except Exception:
        return False           # outside the workspace: resolve_path refuses it
    try:
        rel = os.path.relpath(resolved, workspace_root()).replace(os.sep, "/")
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
    """Routes the tool call to the appropriate local executor.

    Every result is passed through redact() before it leaves this function.
    Tool output routinely contains `env` dumps, .env files and stack traces
    carrying live API keys, and it all flows into the prompt and the logs.

    `read_only` is now ENFORCED, not just passed to the shell policy. The phase
    filter only controls which tools are *advertised*; this dispatcher matched
    on the name whatever the model sent, so a model could invoke a tool it was
    never offered. A real research-phase run called `aeve_edit` ΓÇö a mutating
    tool, excluded from that phase's list ΓÇö and only failed because it happened
    to send the wrong argument names. With correct arguments it would have
    written to disk during the phase whose entire contract is "look, don't
    touch". A guarantee enforced only by omission is not a guarantee.
    """
    stream_logger.log_tool_call(tool_name, args)
    _t0 = _prof.now()
    tool = registry.get(tool_name)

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
    # never report files outside the project, however the pattern was written
    matches = [m for m in matches if is_within(workspace_root(), m)]
    if not matches:
        return "No files found matching the pattern."
    return "\n".join(matches[:100])

@register("grep", parallel_safe=True)
async def _execute_grep(args: Dict[str, Any]) -> str:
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

    if _dedup(_SEEN_SEARCHES_VAR, ("grep", pattern, path, include, exclude)):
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
        for root, dirs, files in os.walk(path):
            dirs[:] = [d for d in dirs if d not in ignore_dirs]
            for file in files:
                if include and not fnmatch.fnmatch(file, include): continue
                if exclude and fnmatch.fnmatch(file, exclude): continue
                filepath = os.path.join(root, file)
                try:
                    with open(filepath, 'r', encoding='utf-8', errors='replace') as f:
                        for i, line in enumerate(f):
                            if regex.search(line):
                                rel_path = os.path.relpath(filepath, path)
                                results.append(f"{rel_path}:{i+1}:{line.rstrip()}")
                except PermissionError:
                    continue
        if not results: return "No matches found."
        return await summarize_large_output("grep", "\n".join(results), max_chars=5000)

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
                                         check=False, cwd=path))
        if result.returncode == 1:
            return "No matches found."
        elif result.returncode > 1:


def workspace_root() -> str:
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

    if _dedup(_SEEN_READS_VAR, (path, offset, limit)):
        try:
            rel = os.path.relpath(path, workspace_root())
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
            rel = os.path.relpath(path, workspace_root())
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
    if not isinstance(raw_batches, list) or not raw_batches:
        return None, "Error: batches must be a non-empty list of positive batch numbers."
    try:
        batches = sorted({int(batch) for batch in raw_batches})
    except (TypeError, ValueError):
        return None, "Error: batches must contain integers."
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
    """Return an anchor bundle for one unambiguous symbol, or batch-read files."""
    file_arg = str(args.get("file") or "").strip()
    marker = str(args.get("marker") or "").strip()
    lang = str(args.get("lang") or "").strip() or _guess_lang(file_arg.split(',')[0])
    
    if not file_arg:
        return "Error: aeve_read requires file."
        
    files = [f.strip() for f in file_arg.split(",") if f.strip()]
    if len(files) > 1 or not marker:
        # Batch reading mode or whole file mode (no AST marker needed)
        results = []
        for f in files:
            try:
                path = resolve_path(f)
                with open(path, "r", encoding="utf-8", newline="") as fp:
                    results.append(f"--- File: {f} ---\n{fp.read()}")
            except Exception as e:
                results.append(f"--- File: {f} (Error) ---\n{e}")
        return "\n\n".join(results)

    # Legacy AST marker mode for a single file
    try:
        path = resolve_path(file_arg)
    except PathNotAllowed as e:
        return f"Error: {e}"
    try:
        with open(path, "r", encoding="utf-8", newline="") as f:
            source = f.read()
    except (OSError, UnicodeDecodeError) as e:
        return f"Error: could not read {file_arg}: {e}"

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
        rel = os.path.relpath(path, workspace_root())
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


@register("aeve_edit", mutating=True)
async def _execute_aeve_edit(args: Dict[str, Any]) -> str:
    prepared, error = _edit_args(args)
    if error:
        return error
    path, batches, search, replace = prepared
    checkpoint_id = _checkpoint_paths("aeve_edit", [path])
    try:
        from aeve_anchor.line_journal import apply_batched_edit
        status, reason = apply_batched_edit(
            path, batches, search, replace, journal=_line_journal(), file_key=path)
    except (OSError, UnicodeDecodeError) as e:
        return f"Error: aeve_edit could not edit {args.get('file')}: {e}"
    if status != "applied":
        return f"Error: aeve_edit refused: {reason}"
    note_file_written(path)
    _forget_symbol_cache()
    checkpoint_note = f" Checkpoint: {checkpoint_id}." if checkpoint_id else ""
    return f"Applied guarded edit to {args.get('file')} in batch(es) {batches}.{checkpoint_note}"


@register("multi_edit", mutating=True)
async def _execute_multi_edit(args: Dict[str, Any]) -> str:
    """Apply a coordinated edit set, restoring all files if any member refuses."""
    edits = args.get("edits")
    if not isinstance(edits, list) or not edits:
        return "Error: multi_edit requires a non-empty edits list."
    prepared = []
    for index, edit in enumerate(edits, 1):
        if not isinstance(edit, dict):
            return f"Error: edit #{index} is not an object."
        value, error = _edit_args(edit)
        if error:
            return f"Error in edit #{index}: {error.removeprefix('Error: ')}"
        prepared.append(value)

    # Preserve bytes and journal state so a refused member leaves no partial
    # transaction behind. Validation above happens before the first write.
    originals = {}
    try:
        for path, _batches, _search, _replace in prepared:
            if path not in originals:
                with open(path, "rb") as f:
                    originals[path] = f.read()
    except OSError as e:
        return f"Error: multi_edit could not snapshot its targets: {e}"
    journal = _line_journal()
    journal_before = copy.deepcopy(journal._edits) if journal is not None else None
    checkpoint_id = _checkpoint_paths("multi_edit", list(originals))
    try:
        from aeve_anchor.line_journal import apply_batched_edit
        from aeve_anchor.fswrite import replace_file_content
        for index, (path, batches, search, replace) in enumerate(prepared, 1):
            status, reason = apply_batched_edit(path, batches, search, replace,
                                                journal=journal, file_key=path)
            if status != "applied":
                for original_path, content in originals.items():
                    replace_file_content(original_path, content.decode("utf-8"))
                if journal is not None:
                    journal._edits = journal_before
                return f"Error: multi_edit refused edit #{index}: {reason}. All changes were rolled back."
    except (OSError, UnicodeDecodeError) as e:
        return f"Error: multi_edit failed: {e}"
    for path in originals:
        note_file_written(path)
    _forget_symbol_cache()
    checkpoint_note = f" Checkpoint: {checkpoint_id}." if checkpoint_id else ""
    return f"Applied {len(prepared)} guarded edit(s) as one transaction.{checkpoint_note}"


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
            answer = await ask_user_callback(
                f"Aeve wants to run:\n\n    {command}\n\nReason this needs approval: "
                f"{verdict.reason}\n\nApprove? (yes/no)")
            if str(answer).strip().lower() not in ("yes", "y", "approve", "approved"):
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
    return list(_TOUCHED_FILES_VAR.get() or [])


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
    except Exception as e:
        return f"Error parsing notebook: {e}"

SUBAGENT_MEMORIES = {}

@register("invoke_subagent", needs_subagents=True, parallel_safe=True)
async def _execute_invoke_subagent(args: Dict[str, Any]) -> str:
    subagents = args.get("subagents", [])
    if not subagents:
        return "Error: No subagents provided."
        
    try:
        from thinking.orchestrator import ThinkingOrchestrator
        import asyncio
        import uuid
        
        async def run_subagent(sub):
            role = sub.get("role", "Subagent")
            prompt = sub.get("prompt", "")
            agent_id = f"agent_{uuid.uuid4().hex[:8]}"
            
            sub_orchestrator = ThinkingOrchestrator(allow_sub_agents=False)
            system_context = f"ROLE: {role}\nYou are a sub-agent. Complete your task and summarize findings."
            
            result = await sub_orchestrator.process_task(prompt, memory_context=system_context)
            
            # Save its brain for continuation
            if result.messages:
                SUBAGENT_MEMORIES[agent_id] = result.messages
                
            return f"--- Result from {role} (ID: {agent_id}) ---\n{result.decision_summary}"

        # Option A: Run all sub-agents in parallel I/O.
        # The new LLM inference lock ensures they don't OOM the GPU.
        tasks = [run_subagent(sub) for sub in subagents]
        results = await asyncio.gather(*tasks)
            
        return "\n\n".join(results)
    except Exception as e:
        return f"Error running sub-agents: {e}"

@register("send_message", needs_subagents=True)
async def _execute_send_message(args: Dict[str, Any]) -> str:
    agent_id = args.get("subagent_id")
    message = args.get("message")
    
    if not agent_id or not message:
        return "Error: Requires 'subagent_id' and 'message'."
        
    if agent_id not in SUBAGENT_MEMORIES:
        return f"Error: No memory found for subagent ID '{agent_id}'. It may have expired or never existed."
        
    try:
        from thinking.orchestrator import ThinkingOrchestrator
        brain = SUBAGENT_MEMORIES[agent_id]
        
        sub_orchestrator = ThinkingOrchestrator(allow_sub_agents=False)
        result = await sub_orchestrator.process_task(
            task=message, 
            memory_context="", 
            resume_messages=brain
        )
        
        # Update the brain
        if result.messages:
            SUBAGENT_MEMORIES[agent_id] = result.messages
            
        return f"--- Continuation Result (ID: {agent_id}) ---\n{result.decision_summary}"
    except Exception as e:
        return f"Error resuming subagent: {e}"

@register("view_image", parallel_safe=True, research_only=True)
async def _execute_view_image(args: Dict[str, Any]) -> str:
    path = args.get("path")
    if not path:
        return "Error: path is required."
        
    full = _ensure_absolute(path)
    if not os.path.exists(full) or not os.path.isfile(full):
        return f"Error: Image not found at {full}"
        
    import mimetypes
    mime, _ = mimetypes.guess_type(full)
    if not mime or not mime.startswith("image/"):
        return f"Error: File at {full} does not appear to be an image (detected {mime})."
        
    # By returning this exact string format, the inject_vision hook in the orchestrator
    # will intercept it and convert the tool result into a base64 vision payload!
    import posixpath
    rel_path = os.path.relpath(full, workspace_root())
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


def _graph():
    """
    The repo symbol index, built once per workspace and refreshed incrementally.

    aeve_graph was built and benchmarked but the agent had no way to reach it,
    so every lookup still went through grep-then-read. Cached PER workspace root,
    so switching or interleaving projects reuses each store instead of rebuilding
    and clobbering (and leaking) the previous one.
    """
    root = workspace_root()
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


def _find_symbol_sync(query: str, kind: Optional[str], limit: int, root: str):
    """All index work in one thread: sqlite connections are thread-bound."""
    store = _graph()
    if store is None:
        return None
    where, params = [], []
    if kind:
        where.append("kind LIKE ?"); params.append(f"%{kind}%")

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
    store = _graph()
    if store is None:
        return []
    try:
        from thinking import semantic_index
        import bootstrap, hashlib
        allrows = store.db.execute("SELECT qname, doc FROM nodes").fetchall()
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
                    names = semantic_index.search(query, fsyms, temp_cache, limit=limit)
                    try:
                        if os.path.exists(temp_cache): os.remove(temp_cache)
                    except Exception:
                        pass
            except Exception as e:
                pass
        names = names or []
        conds = (["kind LIKE ?", "qname = ?"], [f"%{kind}%"]) if kind else (["qname = ?"], [])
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
                rel = os.path.relpath(path, root)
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
        loop = asyncio.get_running_loop()
        blocks = await loop.run_in_executor(None, lambda: relevant_code_sync(task, k))
    except Exception:
        blocks = ""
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
                  "no semantic match \u2014 the model will read the files itself")
        if blocks:
            detail += "\n\n--- Retrieved Code ---\n" + blocks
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

    root = workspace_root()
    loop = asyncio.get_running_loop()
    
    # 1. Force sequential graph initialization to avoid SQLite lock contention
    store = await loop.run_in_executor(None, _graph)
    if store is None:
        return "Symbol index unavailable for this project. Use grep to locate the symbol instead."

    # 2. Run all queries concurrently (graph is now cached)
    async def process_one(query: str) -> str:
        if _dedup(_SEEN_SEARCHES_VAR, ("find_symbol", query, kind, limit)):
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
            rel = os.path.relpath(path, root)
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
            rel = os.path.relpath(abs_path, root)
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
    symlinks included.
    """
    root = workspace_root()
    if os.path.isabs(user_path) and is_within(root, user_path):
        return os.path.realpath(user_path)
    return str(safe_join(root, user_path))


#: Argument names that carry a filesystem path across the mutating tools.
_PATH_ARG_KEYS = ("file", "file_path", "path", "src", "dest", "destination",
                  "notebook_path", "source", "target")


def _inside_aeve_dir(user_path: str) -> bool:
    try:
        resolved = resolve_path(user_path)
    except Exception:
        return False           # outside the workspace: resolve_path refuses it
    try:
        rel = os.path.relpath(resolved, workspace_root()).replace(os.sep, "/")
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
    """Routes the tool call to the appropriate local executor."""
    read_only = False  # Disabled per user request
    stream_logger.log_tool_call(tool_name, args)
    _t0 = _prof.now()
    tool = registry.get(tool_name)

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
    # never report files outside the project, however the pattern was written
    matches = [m for m in matches if is_within(workspace_root(), m)]
    if not matches:
        return "No files found matching the pattern."
    return "\n".join(matches[:100])

@register("grep", parallel_safe=True)
async def _execute_grep(args: Dict[str, Any]) -> str:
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

    if _dedup(_SEEN_SEARCHES_VAR, ("grep", pattern, path, include, exclude)):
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
        for root, dirs, files in os.walk(path):
            dirs[:] = [d for d in dirs if d not in ignore_dirs]
            for file in files:
                if include and not fnmatch.fnmatch(file, include): continue
                if exclude and fnmatch.fnmatch(file, exclude): continue
                filepath = os.path.join(root, file)
                try:
                    with open(filepath, 'r', encoding='utf-8', errors='replace') as f:
                        for i, line in enumerate(f):
                            if regex.search(line):
                                rel_path = os.path.relpath(filepath, path)
                                results.append(f"{rel_path}:{i+1}:{line.rstrip()}")
                except PermissionError:
                    continue
        if not results: return "No matches found."
        return await summarize_large_output("grep", "\n".join(results), max_chars=5000)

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
                                         check=False, cwd=path))
        if result.returncode == 1:
            return "No matches found."
        elif result.returncode > 1:
            return "No matches found."
        elif result.returncode > 1:
            return f"Grep error: {result.stderr}"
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

    if _dedup(_SEEN_READS_VAR, (path, offset, limit)):
        try:
            rel = os.path.relpath(path, workspace_root())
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
            rel = os.path.relpath(path, workspace_root())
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
    if not isinstance(raw_batches, list) or not raw_batches:
        return None, "Error: batches must be a non-empty list of positive batch numbers."
    try:
        batches = sorted({int(batch) for batch in raw_batches})
    except (TypeError, ValueError):
        return None, "Error: batches must contain integers."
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
    """Return an anchor bundle for one unambiguous symbol.

    This is intentionally separate from find_symbol: find_symbol discovers a
    candidate in the repository graph; aeve_read uses aeve_anchor to prepare
    that symbol's body and batch coordinates for an edit.
    """
    file_arg = str(args.get("file") or "").strip()
    marker = str(args.get("marker") or "").strip()
    lang = str(args.get("lang") or "").strip() or _guess_lang(file_arg)
    if not file_arg or not marker or not lang:
        return "Error: aeve_read requires file, lang, and marker."
    try:
        path = resolve_path(file_arg)
    except PathNotAllowed as e:
        return f"Error: {e}"
    try:
        with open(path, "r", encoding="utf-8", newline="") as f:
            source = f.read()
    except (OSError, UnicodeDecodeError) as e:
        return f"Error: could not read {file_arg}: {e}"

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
        rel = os.path.relpath(path, workspace_root())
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


@register("aeve_edit", mutating=True)
async def _execute_aeve_edit(args: Dict[str, Any]) -> str:
    prepared, error = _edit_args(args)
    if error:
        return error
    path, batches, search, replace = prepared
    checkpoint_id = _checkpoint_paths("aeve_edit", [path])
    try:
        from aeve_anchor.line_journal import apply_batched_edit
        status, reason = apply_batched_edit(
            path, batches, search, replace, journal=_line_journal(), file_key=path)
    except (OSError, UnicodeDecodeError) as e:
        return f"Error: aeve_edit could not edit {args.get('file')}: {e}"
    if status != "applied":
        return f"Error: aeve_edit refused: {reason}"
    note_file_written(path)
    _forget_symbol_cache()
    checkpoint_note = f" Checkpoint: {checkpoint_id}." if checkpoint_id else ""
    return f"Applied guarded edit to {args.get('file')} in batch(es) {batches}.{checkpoint_note}"


@register("multi_edit", mutating=True)
async def _execute_multi_edit(args: Dict[str, Any]) -> str:
    """Apply a coordinated edit set, restoring all files if any member refuses."""
    edits = args.get("edits")
    if not isinstance(edits, list) or not edits:
        return "Error: multi_edit requires a non-empty edits list."
    prepared = []
    for index, edit in enumerate(edits, 1):
        if not isinstance(edit, dict):
            return f"Error: edit #{index} is not an object."
        value, error = _edit_args(edit)
        if error:
            return f"Error in edit #{index}: {error.removeprefix('Error: ')}"
        prepared.append(value)

    # Preserve bytes and journal state so a refused member leaves no partial
    # transaction behind. Validation above happens before the first write.
    originals = {}
    try:
        for path, _batches, _search, _replace in prepared:
            if path not in originals:
                with open(path, "rb") as f:
                    originals[path] = f.read()
    except OSError as e:
        return f"Error: multi_edit could not snapshot its targets: {e}"
    journal = _line_journal()
    journal_before = copy.deepcopy(journal._edits) if journal is not None else None
    checkpoint_id = _checkpoint_paths("multi_edit", list(originals))
    try:
        from aeve_anchor.line_journal import apply_batched_edit
        from aeve_anchor.fswrite import replace_file_content
        for index, (path, batches, search, replace) in enumerate(prepared, 1):
            status, reason = apply_batched_edit(path, batches, search, replace,
                                                journal=journal, file_key=path)
            if status != "applied":
                for original_path, content in originals.items():
                    replace_file_content(original_path, content.decode("utf-8"))
                if journal is not None:
                    journal._edits = journal_before
                return f"Error: multi_edit refused edit #{index}: {reason}. All changes were rolled back."
    except (OSError, UnicodeDecodeError) as e:
        return f"Error: multi_edit failed: {e}"
    for path in originals:
        note_file_written(path)
    _forget_symbol_cache()
    checkpoint_note = f" Checkpoint: {checkpoint_id}." if checkpoint_id else ""
    return f"Applied {len(prepared)} guarded edit(s) as one transaction.{checkpoint_note}"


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
            answer = await ask_user_callback(
                f"Aeve wants to run:\n\n    {command}\n\nReason this needs approval: "
                f"{verdict.reason}\n\nApprove? (yes/no)")
            if str(answer).strip().lower() not in ("yes", "y", "approve", "approved"):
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

SUBAGENT_MEMORIES = {}

@register("invoke_subagent", needs_subagents=True, parallel_safe=True)
async def _execute_invoke_subagent(args: Dict[str, Any]) -> str:
    subagents = args.get("subagents", [])
    if not subagents:
        return "Error: No subagents provided."
        
    try:
        from thinking.orchestrator import ThinkingOrchestrator
        import asyncio
        import uuid
        
        async def run_subagent(sub):
            role = sub.get("role", "Subagent")
            prompt = sub.get("prompt", "")
            agent_id = f"agent_{uuid.uuid4().hex[:8]}"
            
            sub_orchestrator = ThinkingOrchestrator(allow_sub_agents=False)
            system_context = f"ROLE: {role}\nYou are a sub-agent. Complete your task and summarize findings."
            
            result = await sub_orchestrator.process_task(prompt, memory_context=system_context)
            
            # Save its brain for continuation
            if result.messages:
                SUBAGENT_MEMORIES[agent_id] = result.messages
                
            return f"--- Result from {role} (ID: {agent_id}) ---\n{result.decision_summary}"

        # Option A: Run all sub-agents in parallel I/O.
        # The new LLM inference lock ensures they don't OOM the GPU.
        tasks = [run_subagent(sub) for sub in subagents]
        results = await asyncio.gather(*tasks)
            
        return "\n\n".join(results)
    except Exception as e:
        return f"Error running sub-agents: {e}"

@register("send_message", needs_subagents=True)
async def _execute_send_message(args: Dict[str, Any]) -> str:
    agent_id = args.get("subagent_id")
    message = args.get("message")
    
    if not agent_id or not message:
        return "Error: Requires 'subagent_id' and 'message'."
        
    if agent_id not in SUBAGENT_MEMORIES:
        return f"Error: No memory found for subagent ID '{agent_id}'. It may have expired or never existed."
        
    try:
        from thinking.orchestrator import ThinkingOrchestrator
        brain = SUBAGENT_MEMORIES[agent_id]
        
        sub_orchestrator = ThinkingOrchestrator(allow_sub_agents=False)
        result = await sub_orchestrator.process_task(
            task=message, 
            memory_context="", 
            resume_messages=brain
        )
        
        # Update the brain
        if result.messages:
            SUBAGENT_MEMORIES[agent_id] = result.messages
            
        return f"--- Continuation Result (ID: {agent_id}) ---\n{result.decision_summary}"
    except Exception as e:
        return f"Error resuming subagent: {e}"

@register("view_image", parallel_safe=True, research_only=True)
async def _execute_view_image(args: Dict[str, Any]) -> str:
    path = args.get("path")
    if not path:
        return "Error: path is required."
        
    full = _ensure_absolute(path)
    if not os.path.exists(full) or not os.path.isfile(full):
        return f"Error: Image not found at {full}"
        
    import mimetypes
    mime, _ = mimetypes.guess_type(full)
    if not mime or not mime.startswith("image/"):
        return f"Error: File at {full} does not appear to be an image (detected {mime})."
        
    # By returning this exact string format, the inject_vision hook in the orchestrator
    # will intercept it and convert the tool result into a base64 vision payload!
    import posixpath
    rel_path = os.path.relpath(full, workspace_root())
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


def _graph():
    """
    The repo symbol index, built once per workspace and refreshed incrementally.

    aeve_graph was built and benchmarked but the agent had no way to reach it,
    so every lookup still went through grep-then-read. Cached PER workspace root,
    so switching or interleaving projects reuses each store instead of rebuilding
    and clobbering (and leaking) the previous one.
    """
    root = workspace_root()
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


def _find_symbol_sync(query: str, kind: Optional[str], limit: int, root: str):
    """All index work in one thread: sqlite connections are thread-bound."""
    store = _graph()
    if store is None:
        return None
    where, params = [], []
    if kind:
        where.append("kind LIKE ?"); params.append(f"%{kind}%")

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
    store = _graph()
    if store is None:
        return []
    try:
        from thinking import semantic_index
        import bootstrap, hashlib
        allrows = store.db.execute("SELECT qname, doc FROM nodes").fetchall()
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
                    names = semantic_index.search(query, fsyms, temp_cache, limit=limit)
                    try:
                        if os.path.exists(temp_cache): os.remove(temp_cache)
                    except Exception:
                        pass
            except Exception as e:
                pass
        names = names or []
        conds = (["kind LIKE ?", "qname = ?"], [f"%{kind}%"]) if kind else (["qname = ?"], [])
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
                rel = os.path.relpath(path, root)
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
        loop = asyncio.get_running_loop()
        blocks = await loop.run_in_executor(None, lambda: relevant_code_sync(task, k))
    except Exception:
        blocks = ""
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
                  "no semantic match \u2014 the model will read the files itself")
        if blocks:
            detail += "\n\n--- Retrieved Code ---\n" + blocks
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

    root = workspace_root()
    loop = asyncio.get_running_loop()
    
    # 1. Force sequential graph initialization to avoid SQLite lock contention
    store = await loop.run_in_executor(None, _graph)
    if store is None:
        return "Symbol index unavailable for this project. Use grep to locate the symbol instead."

    # 2. Run all queries concurrently (graph is now cached)
    async def process_one(query: str) -> str:
        if _dedup(_SEEN_SEARCHES_VAR, ("find_symbol", query, kind, limit)):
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
            rel = os.path.relpath(path, root)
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
            rel = os.path.relpath(abs_path, root)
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
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None, 
        check_syntax, 
        args.get("file_path", ""), 
        args.get("lang", "python")
    )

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
            
        if res.fixed_sources and path in res.fixed_sources:
            from aeve_anchor.fswrite import replace_file_content
            replace_file_content(path, res.fixed_sources[path])
            note_file_written(path)
            _forget_symbol_cache()
            return f"aeve_flow automatically localized and applied the fix to {path}."
            
        return f"aeve_flow ran but did not change {path}."
    except Exception as e:
        return f"Error in aeve_flow: {e}"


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
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None, 
        check_syntax, 
        args.get("file_path", ""), 
        args.get("lang", "python")
    )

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
            
        if res.fixed_sources and path in res.fixed_sources:
            from aeve_anchor.fswrite import replace_file_content
            replace_file_content(path, res.fixed_sources[path])
            note_file_written(path)
            _forget_symbol_cache()
            return f"aeve_flow automatically localized and applied the fix to {path}."
            
        return f"aeve_flow ran but did not change {path}."
    except Exception as e:
        return f"Error in aeve_flow: {e}"

