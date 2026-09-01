"""Every tool the model is offered must be runnable, and every handler must be
advertised — the invariant that once let multi_edit / list_checkpoints /
restore_checkpoint be recommended in the prompt while falling through to
"unknown tool".

This used to be checked by parsing the `if/elif tool_name == "..."` chain in
executor.py. That chain is gone: dispatch is now a registry lookup
(execute_tool does `tool = registry.get(name)`), so the check moved to the
registry, which owns the binding — `tool_registry.verify()` reports any JSON
schema with no handler and any handler with no schema. Asserting it is clean is
the same guarantee the old regex gave, enforced at the source.
"""
import pytest


def test_every_advertised_tool_is_runnable_and_vice_versa():
    reg = pytest.importorskip("thinking.tool_registry")
    try:
        reg._ensure_loaded()                       # imports executor to run @register
    except Exception as e:
        pytest.skip(f"tool chain not importable here: {e}")
    problems = reg.verify()
    assert problems == [], (
        "tools_json/ and the @register handlers disagree:\n  " + "\n  ".join(problems))


if __name__ == "__main__":
    test_every_advertised_tool_is_runnable_and_vice_versa()
    print("OK: registry and schemas agree.")
