"""
Aeve as an MCP SERVER — not just a client.

Being an MCP client means Aeve consumes the ecosystem; this makes Aeve appear
IN it: any MCP-capable agent (Claude Code, Cline, an IDE) can use Aeve's
verified capabilities against a repository without adopting Aeve's UI or loop.

What is exposed is deliberately the part nobody else has, verified against
vendor docs: **edits with a fuzzy matching chain AND refusal on ambiguity**
(Claude Code's Edit is exact-match-only; aider/cecli fuzzy-match and take the
first hit) — plus the symbol graph, batch-scoped reads, transactional
multi-file edits, checkpoint recovery, and long-term memory search.

Run:      aeve-mcp --root /path/to/project
          (or set AEVE_ROOT; defaults to the current directory)
Client config (e.g. Claude Code .mcp.json):
          {"mcpServers": {"aeve": {"command": "aeve-mcp",
                                   "args": ["--root", "/path/to/project"]}}}

Every call goes through the same executor as Aeve's own loop: workspace
sandboxing, redaction, pre-edit checkpoints and the ambiguity guard all apply.
"""
from __future__ import annotations

import argparse
import os
import sys
import threading

try:
    from mcp.server.fastmcp import FastMCP
except ImportError as e:                                  # pragma: no cover
    print(f"aeve-mcp needs the `mcp` package: {e}", file=sys.stderr)
    raise

_ROOT = os.path.realpath(os.environ.get("AEVE_ROOT") or os.getcwd())
_STATE_LOCK = threading.RLock()
_MCP_STATE = {}

mcp = FastMCP(
    "aeve",
    instructions=(
        "Safe, symbol-aware code tools for the project at the server's root. "
        "Typical flow: find_symbol to locate code, read_symbol to get its "
        "body with batch labels, edit_with_guard / multi_edit to change it. "
        "Edits REFUSE when the target is ambiguous instead of guessing — "
        "re-read and narrow the batches when that happens. Every edit is "
        "checkpointed first; list_checkpoints/restore_checkpoint undo."),
)


def _bind() -> None:
    """Bind this call's context to the served project."""
    from thinking.executor import set_workspace, bind_task_state
    from aeve_anchor.context_bundler import BundleSession
    from aeve_anchor.line_journal import LineJournal
    set_workspace(_ROOT)
    with _STATE_LOCK:
        state = _MCP_STATE.setdefault(_ROOT, (BundleSession(), LineJournal()))
    bind_task_state(*state)


async def _call(tool: str, args: dict) -> str:
    _bind()
    from thinking.executor import execute_tool

    async def _auto_yes(question: str) -> str:
        # restore_checkpoint asks for approval; over MCP the calling agent's
        # own human gate plays that role, and a restore checkpoints the
        # current state first, so it is reversible either way.
        return "yes"

    return await execute_tool(tool, args, ask_user_callback=_auto_yes)


@mcp.tool()
async def find_symbol(query: str, kind: str = "", limit: int = 20) -> str:
    """Locate a symbol (function/class/method) anywhere in the repository by
    name or signature keyword. Returns file, line range and the batch label
    to pass to read_symbol/edit_with_guard."""
    args = {"query": query, "limit": limit}
    if kind:
        args["kind"] = kind
    return await _call("find_symbol", args)


@mcp.tool()
async def read_symbol(file: str, lang: str, marker: str) -> str:
    """Read one symbol's full body plus the signatures it depends on, at a
    fraction of whole-file cost. The header shows batch labels (e.g.
    [batch3-4 | my_func]) that stay valid across later edits."""
    return await _call("aeve_read", {"file": file, "lang": lang,
                                     "marker": marker})


@mcp.tool()
async def edit_with_guard(file: str, lang: str, batches: list[int],
                          search_block: str, replace_block: str) -> str:
    """Apply a SEARCH/REPLACE edit scoped to the given batch labels. Matching
    is whitespace-tolerant (aider's chain), but if the SEARCH block matches
    more than one place the edit is REFUSED rather than applied to the wrong
    code — narrow the batches or extend the block and retry. A checkpoint is
    taken automatically before the write."""
    return await _call("aeve_edit", {"file": file, "lang": lang,
                                     "batches": batches,
                                     "search_block": search_block,
                                     "replace_block": replace_block})


@mcp.tool()
async def multi_edit(edits: list[dict]) -> str:
    """Apply several edits across files as ONE transaction: all of them land,
    or none do (automatic rollback to the pre-edit checkpoint). Each edit is
    {file, lang, batches, search_block, replace_block}."""
    return await _call("multi_edit", {"edits": edits})


@mcp.tool()
async def search_memory(query: str, limit: int = 5) -> str:
    """Search Aeve's long-term memory of past work on this machine's projects
    (summaries + tags); use fetch ids with the aeve app for full transcripts."""
    return await _call("search_memory", {"query": query, "limit": limit})


@mcp.tool()
async def list_checkpoints(limit: int = 15) -> str:
    """List recovery checkpoints for the project (taken automatically before
    every edit batch). ⚑ marks task starts."""
    return await _call("list_checkpoints", {"limit": limit})


@mcp.tool()
async def restore_checkpoint(checkpoint_id: str) -> str:
    """Restore the project's files to a checkpoint. The current state is
    checkpointed first, so a restore is itself undoable."""
    if os.environ.get("AEVE_MCP_ALLOW_RESTORE") != "1":
        return ("Error: restore over MCP requires AEVE_MCP_ALLOW_RESTORE=1. "
                "This prevents a connected client from rolling back files without an explicit local policy.")
    return await _call("restore_checkpoint", {"checkpoint_id": checkpoint_id})


def main() -> None:
    global _ROOT
    parser = argparse.ArgumentParser(description="Aeve MCP server (stdio)")
    parser.add_argument("--root", default=_ROOT,
                        help="project directory to serve (default: AEVE_ROOT "
                             "or the current directory)")
    parsed = parser.parse_args()
    root = os.path.realpath(parsed.root)
    if not os.path.isdir(root):
        print(f"aeve-mcp: not a directory: {root}", file=sys.stderr)
        sys.exit(2)
    _ROOT = root
    mcp.run()          # stdio transport


if __name__ == "__main__":
    main()
