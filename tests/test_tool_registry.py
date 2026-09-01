"""The tool registry is the single source of truth for what a tool IS (A2).
These lock the invariants that source-of-truth must keep:

  * verify() is clean — every JSON schema has a handler and every handler a
    schema, so a tool can never be advertised-but-unrunnable again.
  * a mutating tool is never parallel-safe — concurrent writes have no order.
  * phase selection derives correctly from the flags: research withholds
    mutating tools and the persistent background shell; execution withholds the
    research-only memory readers; MCP tools (absent from the registry) appear in
    execution only; `agent` is gated on sub-agents.

Skips cleanly if the tool chain can't import in this environment; on a complete
checkout (and in CI) it runs.
"""
import pytest


def _load():
    reg = pytest.importorskip("thinking.tool_registry")
    ts = pytest.importorskip("thinking.tool_schema")
    try:
        reg._ensure_loaded()                       # imports executor to run @register
    except Exception as e:                          # incomplete tree / missing dep
        pytest.skip(f"tool chain not importable here: {e}")
    return reg, ts


def test_registry_is_consistent():
    reg, _ = _load()
    problems = reg.verify()
    assert problems == [], "registry inconsistencies:\n  " + "\n  ".join(problems)


def test_no_mutating_tool_is_parallel_safe():
    reg, _ = _load()
    bad = [n for n, t in reg.all_tools().items() if t.mutating and t.parallel_safe]
    assert not bad, f"mutating tools marked parallel_safe (undefined write order): {bad}"


def test_parallel_safe_accessor_is_callable_and_derived():
    reg, ts = _load()
    assert callable(ts.PARALLEL_SAFE_TOOLS), "orchestrators call PARALLEL_SAFE_TOOLS()"
    ps = ts.PARALLEL_SAFE_TOOLS()
    assert isinstance(ps, set)
    assert ps == reg.parallel_safe_tools()          # no second source of truth
    assert "read" in ps and "aeve_edit" not in ps   # a read is safe; an edit is not


def test_phase_selection_rules():
    reg, ts = _load()
    mcp = {"name": "mcp_x", "description": "d",
           "input_schema": {"type": "object", "properties": {}}}
    tools = ts.load_tools() + [mcp]
    research = {ts.tool_name(t) for t in ts.select(list(tools), phase="research")}
    execution = {ts.tool_name(t) for t in ts.select(list(tools), phase="execution")}

    # research is read-only: no mutating tool, and no persistent background shell
    assert not (research & reg.mutating_tools())
    assert "bash" in research and "bash_background" not in research
    # research-only memory readers: offered in research, withheld from execution
    assert {"fetch_memory", "search_memory"} <= research
    assert not ({"fetch_memory", "search_memory"} & execution)
    # MCP tools are unknown side effects → execution only
    assert "mcp_x" in execution and "mcp_x" not in research

    # sub-agents gate `agent` in both phases
    exec_no = {ts.tool_name(t) for t in ts.select(list(tools), "execution", allow_sub_agents=False)}
    exec_yes = {ts.tool_name(t) for t in ts.select(list(tools), "execution", allow_sub_agents=True)}
    assert "agent" not in exec_no and "agent" in exec_yes


if __name__ == "__main__":
    for fn in (test_registry_is_consistent, test_no_mutating_tool_is_parallel_safe,
               test_parallel_safe_accessor_is_callable_and_derived, test_phase_selection_rules):
        fn()
    print("OK: tool registry invariants hold.")
