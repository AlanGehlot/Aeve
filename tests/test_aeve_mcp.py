"""
The live MCP server surface (gap #8): Aeve as an MCP *server*.
Checks registration and that tools route through the real executor.
"""
import asyncio
import os
import shutil
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

pytest.importorskip("mcp", reason="mcp package not installed")


def test_all_tools_registered():
    import aeve_mcp
    tools = asyncio.run(aeve_mcp.mcp.list_tools())
    names = {t.name for t in tools}
    assert {"find_symbol", "read_symbol", "edit_with_guard", "multi_edit",
            "search_memory", "list_checkpoints", "restore_checkpoint"} <= names


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_edit_with_guard_refuses_ambiguity_end_to_end(tmp_path, monkeypatch):
    import aeve_mcp
    ws = str(tmp_path)
    with open(os.path.join(ws, "m.py"), "w", newline="") as f:
        f.write("def a():\n    x = 1\n\ndef b():\n    x = 1\n")
    monkeypatch.setattr(aeve_mcp, "_ROOT", os.path.realpath(ws))
    res = asyncio.run(aeve_mcp.edit_with_guard(
        "m.py", "python", [1], "    x = 1", "    x = 2"))
    # ambiguity guard: refused, and the fuzzy fallback ALSO refuses (two hits)
    assert "applied" not in res.split("\n")[0].lower() or "fallback" not in res
    body = open(os.path.join(ws, "m.py")).read()
    assert body.count("x = 1") == 2          # nothing silently rewritten
