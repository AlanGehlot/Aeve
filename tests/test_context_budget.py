"""Context compaction bounds the ReAct history to fit the model's window, and the
resume-prompt peeler stops a failed resume from ballooning. Both are pure and
import-light, so they run anywhere.
"""
import importlib.util
import types
import pytest


def _load(path, name, stubs=None):
    for n, mod in (stubs or {}).items():
        import sys
        sys.modules[n] = mod
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


cb = _load("thinking/context_budget.py", "cb")


def _history(n_tools, result_chars):
    msgs = [{"role": "system", "content": "S" * 500},
            {"role": "user", "content": "write me a 2d chess game"}]
    for i in range(n_tools):
        msgs.append({"role": "assistant", "content": "", "tool_calls": [{"id": f"c{i}"}]})
        msgs.append({"role": "tool", "tool_call_id": f"c{i}", "name": "read",
                     "content": "X" * result_chars})
    return msgs


def _size(ms):
    return sum(len(m.get("content") or "") for m in ms)


def test_noop_when_under_budget():
    small = _history(3, 500)
    cfg = types.SimpleNamespace(max_context_chars=1_000_000)
    assert cb.compact_messages(small, cfg) is small        # same object, untouched


def test_elides_old_keeps_recent():
    msgs = _history(12, 6000)                                # 72k of tool text
    cfg = types.SimpleNamespace(max_context_chars=60000)
    out = cb.compact_messages(msgs, cfg)
    assert _size(out) <= 60000
    tools = [m for m in out if m.get("role") == "tool"]
    kept = [m for m in tools if not m["content"].startswith("[earlier")]
    assert len(kept) >= cb.KEEP_RECENT - 6 and len(kept) <= cb.KEEP_RECENT + 6
    # pairing intact: every tool msg still has its id, nothing removed
    assert all(m.get("tool_call_id") for m in tools)
    assert len(out) == len(msgs)


def test_tiny_budget_truncates_recent_too():
    # 6 recent results of 20k each = 120k alone; a 24k window (8k-token local
    # model) forces stage-2 truncation of the recent ones as well.
    msgs = _history(12, 20000)
    cfg = types.SimpleNamespace(max_context_chars=24000)
    out = cb.compact_messages(msgs, cfg)
    assert _size(out) <= 24000, f"still {_size(out)} > 24000"
    # system + task preserved verbatim
    assert out[0]["content"] == msgs[0]["content"]
    assert out[1]["content"] == msgs[1]["content"]
    assert len(out) == len(msgs)
    assert all(m.get("tool_call_id") for m in out if m.get("role") == "tool")


def test_default_budget_used_when_unset():
    assert cb.budget_chars(types.SimpleNamespace()) == cb.DEFAULT_MAX_CHARS
    assert cb.budget_chars(types.SimpleNamespace(max_context_chars=0)) == cb.DEFAULT_MAX_CHARS
    assert cb.budget_chars(types.SimpleNamespace(max_context_chars=24000)) == 24000


# ---- resume-nesting peeler ----
_ml = types.ModuleType("memory.logger")
_ml.get_logger = lambda n: types.SimpleNamespace(debug=lambda *a: None, info=lambda *a: None)
rs = _load("thinking/run_state.py", "rs",
           stubs={"memory": types.ModuleType("memory"), "memory.logger": _ml})


def test_resume_prompt_does_not_nest():
    original = "write me a 2d chess with gui not just terminal"
    once = rs.resume_prompt({"task": original, "phase": "execution",
                             "decision": "Direct implementation.", "steps_done": 0})
    twice = rs.resume_prompt({"task": once, "phase": "execution", "steps_done": 3})
    thrice = rs.resume_prompt({"task": twice, "phase": "execution", "steps_done": 5})
    assert rs.clean_task(once) == original
    assert rs.clean_task(twice) == original
    # the deepest wrap still contains the real task exactly ONCE — no balloon
    assert thrice.count(original) == 1, "resume prompt is still nesting"


def test_clean_task_passthrough():
    assert rs.clean_task("just a normal task") == "just a normal task"
    assert rs.clean_task("") == ""


if __name__ == "__main__":
    for fn in (test_noop_when_under_budget, test_elides_old_keeps_recent,
               test_tiny_budget_truncates_recent_too, test_default_budget_used_when_unset,
               test_resume_prompt_does_not_nest, test_clean_task_passthrough):
        fn()
    print("OK: compaction + resume peeler behave.")
