"""
Tests for the fast-path work: depth triage, platform-safe command splitting,
tradeoff transcript condensing, and cache-breakpoint idempotency.

These are the pieces that decide whether a task pays ~90s of pre-execution
overhead and whether Windows paths burn model round trips, so they get pinned.
Everything here is pure-Python: no model calls, no network, no event loop.
"""
import asyncio
import sys
import types
import pytest

# thinking.orchestrator imports litellm/instructor at module scope; stub them
# so the pure helpers stay testable in a minimal environment.
for _name in ("litellm", "instructor"):
    if _name not in sys.modules:
        _m = types.ModuleType(_name)
        if _name == "litellm":
            _m.acompletion = None
        if _name == "instructor":
            _m.from_litellm = lambda *a, **k: None
        sys.modules[_name] = _m

from thinking import triage
from security import split_command, classify_command, ALLOW


# --------------------------------------------------------------------------- #
# Depth heuristics
# --------------------------------------------------------------------------- #

DIRECT_TASKS = [
    # the run that motivated all of this
    "create file and make sure it have graphics 2d not just terminal then build it to exe and run it",
    "can you create tetris in cpp",
    "write a snake game in python",
    "make a simple calculator app",
    "create hello.cpp and compile it",
    "generate a README file for this",
    "fix the typo in the error message",
    "build me a landing page in html",
]

DELIBERATE_TASKS = [
    "refactor the memory pipeline to use asyncio properly",
    "redesign the retrieval layer",
    "migrate the storage to postgres",
    "restructure the project so the graph is a standalone package",
    "what's the best way to integrate the resolver across the codebase",
    "rewrite the whole app in rust",
]


@pytest.mark.parametrize("task", DIRECT_TASKS)
def test_heuristic_depth_direct(task):
    assert triage.heuristic_depth(task) == triage.DIRECT


@pytest.mark.parametrize("task", DELIBERATE_TASKS)
def test_heuristic_depth_deliberate_or_defers(task):
    # deliberate signals must never be classified DIRECT by the heuristic;
    # None (defer to classifier) is acceptable, DIRECT is not
    assert triage.heuristic_depth(task) != triage.DIRECT


def test_depth_setting_overrides():
    async def _run():
        assert await triage.depth("create tetris in cpp", setting="always") \
            == triage.DELIBERATE
        assert await triage.depth("refactor everything", setting="never") \
            == triage.DIRECT
        # auto + confident heuristic: no model needed
        assert await triage.depth("create tetris in cpp", setting="auto") \
            == triage.DIRECT
        # ambiguous with no model available: keep the full pipeline
        assert await triage.depth("hmm do the thing we discussed",
                                  setting="auto", model=None) \
            == triage.DELIBERATE
    asyncio.run(_run())


def test_route_pattern_paths_make_no_model_call():
    async def _run():
        # model=None would crash any code path that tried to call one
        assert await triage.route("hi", model=None) == (triage.CHAT, None)
        mode, depth = await triage.route("what does this repo do?", model=None)
        assert (mode, depth) == (triage.ASK, None)
        mode, depth = await triage.route("create tetris in cpp", model=None)
        assert mode == triage.TASK and depth == triage.DIRECT
        # unknown + no model: the safe old behaviour
        mode, depth = await triage.route("the thing from before, again",
                                         model=None)
        assert mode == triage.TASK and depth == triage.DELIBERATE
    asyncio.run(_run())


def test_mode_triage_unchanged():
    # guard against the depth work disturbing the existing mode heuristics
    assert triage.heuristic_mode("hi") == triage.CHAT
    assert triage.heuristic_mode("thanks!") == triage.CHAT
    assert triage.heuristic_mode("what does core.py do?") == triage.ASK
    assert triage.heuristic_mode("create tetris in cpp") == triage.TASK
    assert triage.heuristic_mode("do it for the other one") is None


# --------------------------------------------------------------------------- #
# Windows path splitting — the "No escaped character" round-trip burner
# --------------------------------------------------------------------------- #

def test_split_windows_trailing_backslash():
    # POSIX shlex raises ValueError("No escaped character") on this; the
    # platform-aware splitter must hand back usable argv instead.
    argv = split_command(r"ls -la D:\Aeve" + "\\", windows=True)
    assert argv is not None
    assert argv[0] == "ls"
    assert argv[-1].rstrip("\\").lower().endswith("aeve")


def test_split_windows_path_not_mangled():
    argv = split_command(r"type C:\Users\alan\file.txt", windows=True)
    assert argv == ["type", r"C:\Users\alan\file.txt"]


def test_split_posix_falls_back_to_none_not_exception():
    # on POSIX the same line is a dangling escape: None tells the executor to
    # hand the raw string to a real shell instead of crashing the tool call
    assert split_command("ls -la D:\\Aeve\\", windows=False) is None


def test_classify_windows_path_command_is_allowed():
    verdict = classify_command(r"g++ tetris.cpp -o tetris.exe")
    assert verdict.decision == ALLOW


# --------------------------------------------------------------------------- #
# Tradeoff transcript condensing
# --------------------------------------------------------------------------- #

def test_condense_tool_results_trims_only_long_tool_output():
    from thinking.orchestrator import _condense_tool_results, _TRADEOFF_TOOL_CHARS
    long_body = "x" * (_TRADEOFF_TOOL_CHARS * 10)
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "u" * 50000},          # never trimmed
        {"role": "tool", "tool_call_id": "1", "content": "short"},
        {"role": "tool", "tool_call_id": "2", "content": long_body},
    ]
    out = _condense_tool_results(msgs)
    assert out[0]["content"] == "sys"
    assert out[1]["content"] == msgs[1]["content"]
    assert out[2]["content"] == "short"
    assert len(out[3]["content"]) < len(long_body)
    assert "trimmed for the trade-off step" in out[3]["content"]
    # live history untouched
    assert msgs[3]["content"] == long_body


# --------------------------------------------------------------------------- #
# Cache breakpoints stay bounded across turns (regression: E6)
# --------------------------------------------------------------------------- #

def test_cache_breakpoints_do_not_accumulate():
    from thinking.cache_manager import PromptCacheManager, MAX_BREAKPOINTS

    def count_marks(msgs):
        n = 0
        for m in msgs:
            c = m.get("content")
            if isinstance(c, list):
                n += sum(1 for b in c
                         if isinstance(b, dict) and "cache_control" in b)
        return n

    messages = [{"role": "system", "content": "s" * 8000},
                {"role": "user", "content": "u" * 8000}]
    for turn in range(8):                       # simulate 8 ReAct turns
        messages = PromptCacheManager.configure_messages_for_caching(
            messages, "anthropic/claude-sonnet-5")
        messages.append({"role": "assistant", "content": f"a{turn}" * 2000})
        messages.append({"role": "tool", "tool_call_id": str(turn),
                         "content": f"t{turn}" * 2000})
        assert count_marks(messages) <= MAX_BREAKPOINTS


def test_cache_noop_for_implicit_providers():
    from thinking.cache_manager import PromptCacheManager
    messages = [{"role": "system", "content": "s" * 8000},
                {"role": "user", "content": "u" * 8000}]
    out = PromptCacheManager.configure_messages_for_caching(
        messages, "openrouter/openrouter/free")
    assert out == messages
