"""
Pins for the 2026-08-17 gap-closure pass: the still-open correctness bugs
(H-1, H-2, H-3, O-4..O-9) and the new feature layers (verify detection, hooks,
run-state resume, gitops, multi_edit transactions, streaming fallback).
No API calls, no models.
"""
import asyncio
import json
import os
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

needs_git = pytest.mark.skipif(shutil.which("git") is None,
                               reason="git not installed")


# --------------------------------------------------------------------------- #
# H-1 — bash failure detection was fully dead
# --------------------------------------------------------------------------- #

def test_bash_exit_parsing_handles_duration_suffix():
    from thinking.orchestrator import _bash_exit_is_failure
    # the real shell.render() format the old int() choked on
    assert _bash_exit_is_failure("Exit Code: 1  (0.3s)\nSTDOUT:\nboom", "pytest") is True
    assert _bash_exit_is_failure("Exit Code: 2  (1.0s)", "python build.py") is True
    assert _bash_exit_is_failure("Exit Code: 127  (0.0s)", "missing_binary") is True
    assert _bash_exit_is_failure("Exit Code: 0  (0.3s)", "pytest") is False


def test_exit_one_from_search_is_an_answer_not_a_failure():
    from thinking.orchestrator import _bash_exit_is_failure
    assert _bash_exit_is_failure("Exit Code: 1  (0.1s)", "grep -rn sfml .") is False
    assert _bash_exit_is_failure("Exit Code: 1  (0.1s)", "ls /bin | grep sfml") is False
    # H-note: `npm test` failing is NOT forgiven just because "test" is a word
    assert _bash_exit_is_failure("Exit Code: 1  (9s)", "npm test") is True
    assert _bash_exit_is_failure("Exit Code: 1  (9s)", "cargo test") is True


# --------------------------------------------------------------------------- #
# H-2 — approving with "yes" was read as a rejection
# --------------------------------------------------------------------------- #

def test_yes_maps_to_proceed_option():
    from thinking.clarify import AskGate, Question, APPROVAL, DECISION
    q = Question(APPROVAL, "Touches package.json", options=["Apply it", "Skip it"],
                 proceed_option="Apply it")
    assert AskGate.parse_answer("yes", q) == "Apply it"
    assert AskGate.parse_answer("y", q) == "Apply it"
    assert AskGate.parse_answer("no", q) == "no"
    assert AskGate.parse_answer("1", q) == "Apply it"
    q2 = Question(DECISION, "Delete 40 lines?",
                  options=["Yes, delete it", "No, keep it"],
                  proceed_option="Yes, delete it")
    assert AskGate.parse_answer("yes", q2) == "Yes, delete it"


# --------------------------------------------------------------------------- #
# H-3 — execution silently capped at the research budget
# --------------------------------------------------------------------------- #

def test_execution_step_floor_beats_shared_budget():
    import inspect
    from thinking import output_orchestrator
    src = inspect.getsource(output_orchestrator.OutputOrchestrator.process_execution)
    assert "max(budget.max_steps or 0, 50)" in src


# --------------------------------------------------------------------------- #
# O-4 — test-edit backstop fired backwards
# --------------------------------------------------------------------------- #

def test_make_tests_pass_is_confirmed_and_explicit_test_work_is_not():
    from thinking.clarify import edit_needs_confirmation
    # the exact anti-pattern: goal is "make tests pass", target is a test file
    q = edit_needs_confirmation("tests/test_user.py", "assert x == 1",
                                "assert x == 2",
                                task="make the failing tests pass")
    assert q is not None
    # explicitly asked to update that test file: no question
    q = edit_needs_confirmation("tests/test_user.py", "a", "b",
                                task="update the assertions in test_user.py")
    assert q is None
    # explicitly asked to fix the tests themselves: no question
    q = edit_needs_confirmation("tests/test_user.py", "a", "b",
                                task="fix the broken tests")
    assert q is None
    # unrelated task editing a test: question
    q = edit_needs_confirmation("tests/test_user.py", "a", "b",
                                task="speed up the login endpoint")
    assert q is not None


# --------------------------------------------------------------------------- #
# O-5 — completion marker no longer matches inside quotes
# --------------------------------------------------------------------------- #

def test_completion_marker_is_line_anchored():
    from thinking.output_orchestrator import _COMPLETE_RE
    assert _COMPLETE_RE.search("did things\n# Execution Complete\n")
    assert _COMPLETE_RE.search("# Execution Complete")
    # quoting the instruction is not completing
    assert not _COMPLETE_RE.search(
        'the prompt says to end with "# Execution Complete" when done')


# --------------------------------------------------------------------------- #
# O-7 — "undo that" is work, not small talk
# --------------------------------------------------------------------------- #

def test_short_imperatives_route_as_tasks():
    from thinking.triage import heuristic_mode, TASK, CHAT
    for phrase in ("undo that", "revert that", "wipe the logs",
                   "kill the server", "retry it", "redo that"):
        assert heuristic_mode(phrase) == TASK, phrase
    assert heuristic_mode("thanks") == CHAT


# --------------------------------------------------------------------------- #
# O-8 — DIRECT no longer fires on existing-system tasks
# --------------------------------------------------------------------------- #

def test_depth_heuristics_existing_vs_greenfield():
    from thinking.triage import heuristic_depth, DIRECT
    # existing-system phrasings must NOT be declared direct
    for phrase in ("implement authentication across the app",
                   "write a new caching layer for the API",
                   "make changes to server.js"):
        assert heuristic_depth(phrase) != DIRECT, phrase
    # genuine greenfield still goes direct with no model call
    for phrase in ("create tetris in cpp",
                   "write a snake game in python",
                   "create file hello.py with a greeting",
                   "build a simple calculator app"):
        assert heuristic_depth(phrase) == DIRECT, phrase


# --------------------------------------------------------------------------- #
# O-9 — for_provider must not mutate the shared tool cache
# --------------------------------------------------------------------------- #

def test_for_provider_leaves_source_tools_untouched():
    from thinking.tool_schema import for_provider
    tool = {"name": "t", "description": "d",
            "parameters": {"type": "object", "additionalProperties": False,
                           "title": "T",
                           "properties": {"a": {"type": "string"}},
                           "required": ["a", "ghost"]}}
    before = json.loads(json.dumps(tool))
    for_provider([tool], "gemini/gemini-3.6-flash")
    for_provider([tool], "openai/gpt-5")
    assert tool == before


# --------------------------------------------------------------------------- #
# patch_tool — CRLF preservation + wrong-block anchor guard (E-M4 / E-M5)
# --------------------------------------------------------------------------- #

def test_patch_normalized_path_keeps_crlf(tmp_path):
    from thinking.patch_tool import apply_patch
    p = os.path.join(tmp_path, "w.py")
    open(p, "wb").write(b"alpha()\r\nbeta()\r\ngamma()\r\n")
    # search uses LF endings → forces the normalized branch
    res = apply_patch(p, "beta()\n", "delta()\n")
    assert res.startswith("Successfully")
    raw = open(p, "rb").read()
    assert b"delta()\r\n" in raw
    assert raw.count(b"\n") == raw.count(b"\r\n")   # no wholesale conversion


def test_fuzzy_refuses_block_missing_named_definition(tmp_path):
    from thinking.patch_tool import apply_patch
    p = os.path.join(tmp_path, "two.py")
    open(p, "w", newline="").write(
        "def save_user(x):\n    validate(x)\n    store(x)\n    return x\n\n"
        "def save_order(x):\n    validate(x)\n    store(x)\n    return x\n")
    # SEARCH names save_profile — similar to both, identical to neither.
    res = apply_patch(
        p,
        "def save_profile(x):\n    validate(x)\n    store(x)\n    return x\n",
        "def save_profile(x):\n    return None\n")
    assert res.startswith("Error")
    body = open(p).read()
    assert "save_user" in body and "save_order" in body   # nothing rewritten


# --------------------------------------------------------------------------- #
# verify — command auto-detection
# --------------------------------------------------------------------------- #

def test_detect_command_variants(tmp_path):
    from thinking.verify import detect_command
    ws = str(tmp_path)
    assert detect_command(ws) is None                     # nothing → no command
    os.makedirs(os.path.join(ws, "tests"))
    assert "pytest" in detect_command(ws)
    shutil.rmtree(os.path.join(ws, "tests"))
    open(os.path.join(ws, "Cargo.toml"), "w").write("[package]\n")
    assert detect_command(ws) == "cargo check --quiet"
    os.remove(os.path.join(ws, "Cargo.toml"))
    open(os.path.join(ws, "package.json"), "w").write(
        json.dumps({"scripts": {"test": "echo \"Error: no test specified\" && exit 1"}}))
    assert detect_command(ws) is None                     # npm placeholder ignored
    open(os.path.join(ws, "package.json"), "w").write(
        json.dumps({"scripts": {"test": "jest"}}))
    assert detect_command(ws) == "npm test --silent"


def test_verification_syntax_failure_detected(tmp_path):
    from thinking.verify import run_verification
    bad = os.path.join(tmp_path, "bad.py")
    open(bad, "w").write("def broken(:\n    pass\n")
    report = asyncio.run(run_verification(str(tmp_path), [bad], setting="off"))
    assert report.ok and not report.ran                   # off means off
    report = asyncio.run(run_verification(str(tmp_path), [bad],
                                          setting="auto"))
    assert report.ok is False
    assert "bad.py" in report.feedback()


# --------------------------------------------------------------------------- #
# hooks — veto and passthrough
# --------------------------------------------------------------------------- #

def _write_ws_hooks(ws):
    os.makedirs(os.path.join(ws, ".aeve"), exist_ok=True)
    fail_cmd = f'"{sys.executable}" -c "import sys; sys.exit(3)"'
    with open(os.path.join(ws, ".aeve", "hooks.json"), "w") as f:
        json.dump({"hooks": [
            {"event": "pre_edit", "command": fail_cmd, "block_on_nonzero": True},
            {"event": "post_edit", "command": fail_cmd},   # non-blocking
        ]}, f)


def test_workspace_hooks_are_ignored_until_the_workspace_is_trusted(tmp_path,
                                                                    monkeypatch):
    """A hooks file inside the workspace is not permission to run it.

    `<workspace>/.aeve/hooks.json` sits inside the model's write sandbox, and
    hooks run through `shell=True` OUTSIDE the command policy — so honouring it
    unconditionally turned "the model wrote a file" into "the model ran a
    command nobody approved and the review pane never showed".
    """
    from thinking import hooks as H
    ws = str(tmp_path / "proj")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    os.makedirs(ws)
    _write_ws_hooks(ws)
    H._CACHE.clear()

    # untrusted: present, parseable, and deliberately not loaded
    assert H.load_hooks(ws) == []
    H.fire(ws, "pre_edit", {"tool": "aeve_edit", "files": ["x.py"]})   # no veto

    # trusted: the user opted in, so they run and can veto
    H.trust_workspace(ws)
    H._CACHE.clear()
    assert H.workspace_is_trusted(ws)
    with pytest.raises(H.HookBlocked):
        H.fire(ws, "pre_edit", {"tool": "aeve_edit", "files": ["x.py"]})


def test_blocking_hook_vetoes_and_nonblocking_does_not(tmp_path, monkeypatch):
    """The user's own ~/.aeve/hooks.json is trusted without ceremony."""
    from thinking import hooks as H
    ws = str(tmp_path / "proj")
    home = tmp_path / "home"
    (home / ".aeve").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    os.makedirs(ws)
    fail_cmd = f'"{sys.executable}" -c "import sys; sys.exit(3)"'
    with open(home / ".aeve" / "hooks.json", "w") as f:
        json.dump({"hooks": [
            {"event": "pre_edit", "command": fail_cmd, "block_on_nonzero": True},
            {"event": "post_edit", "command": fail_cmd},   # non-blocking
        ]}, f)
    H._CACHE.clear()
    with pytest.raises(H.HookBlocked):
        H.fire(ws, "pre_edit", {"tool": "aeve_edit", "files": ["x.py"]})
    H.fire(ws, "post_edit", {"tool": "aeve_edit", "ok": True})   # must not raise
    H.fire(ws, "task_done", {"task": "t"})                       # no hook: no-op


# --------------------------------------------------------------------------- #
# run_state — resumable journal
# --------------------------------------------------------------------------- #

def test_run_state_lifecycle_and_resume_prompt(tmp_path):
    from thinking import run_state as rs
    ws = str(tmp_path)
    w = rs.RunStateWriter(ws, "add auth to the api", conversation_id="c1")
    w.phase("execution", decision="Selected Option 2: middleware")
    w.progress(touched=["/x/api.py"], tool="aeve_edit(file='api.py') → ok",
               steps_done=4)
    state = rs.interrupted(ws)
    assert state and state["phase"] == "execution"
    prompt = rs.resume_prompt(state)
    assert "add auth to the api" in prompt
    assert "middleware" in prompt
    assert "api.py" in prompt
    w.done()
    assert rs.interrupted(ws) is None


# --------------------------------------------------------------------------- #
# gitops — scoped auto-commit
# --------------------------------------------------------------------------- #

@needs_git
def test_commit_task_commits_only_touched_files(tmp_path):
    import gitops
    ws = str(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
    open(os.path.join(ws, "mine.py"), "w").write("user work in progress\n")
    open(os.path.join(ws, "agent.py"), "w").write("agent output\n")
    out = gitops.commit_task(ws, "add the agent module",
                             [os.path.join(ws, "agent.py")])
    assert out and out["files"] == ["agent.py"]
    # the user's half-finished file was NOT swept into the commit
    status = subprocess.run(["git", "status", "--porcelain"], cwd=ws,
                            capture_output=True, text=True).stdout
    assert "?? mine.py" in status
    log = subprocess.run(["git", "log", "-1", "--format=%s"], cwd=ws,
                         capture_output=True, text=True).stdout
    assert log.startswith("aeve: add the agent module")


@needs_git
def test_commit_task_never_raises_outside_a_repo(tmp_path):
    import gitops
    assert gitops.commit_task(str(tmp_path), "t", ["/nope.py"]) is None


# --------------------------------------------------------------------------- #
# multi_edit — the all-or-nothing transaction (gap #4)
# --------------------------------------------------------------------------- #

def _ws_with_files(tmp_path):
    ws = os.path.join(str(tmp_path), "proj")
    os.makedirs(ws)
    for name in ("one.py", "two.py"):
        with open(os.path.join(ws, name), "w", newline="") as f:
            f.write(f"def hello():\n    return '{name}'\n")
    return ws


@needs_git
def test_multi_edit_applies_across_files(tmp_path):
    from thinking.executor import execute_tool, set_workspace, reset_task_state
    ws = _ws_with_files(tmp_path)
    set_workspace(ws)
    reset_task_state()
    result = asyncio.run(execute_tool("multi_edit", {"edits": [
        {"file": "one.py", "lang": "python", "batches": [1],
         "search_block": "    return 'one.py'", "replace_block": "    return 'ONE'"},
        {"file": "two.py", "lang": "python", "batches": [1],
         "search_block": "    return 'two.py'", "replace_block": "    return 'TWO'"},
    ]}))
    assert result.startswith("Status: applied"), result
    assert "'ONE'" in open(os.path.join(ws, "one.py")).read()
    assert "'TWO'" in open(os.path.join(ws, "two.py")).read()


@needs_git
def test_multi_edit_rolls_back_everything_on_failure(tmp_path):
    from thinking.executor import execute_tool, set_workspace, reset_task_state
    ws = _ws_with_files(tmp_path)
    set_workspace(ws)
    reset_task_state()
    result = asyncio.run(execute_tool("multi_edit", {"edits": [
        {"file": "one.py", "lang": "python", "batches": [1],
         "search_block": "    return 'one.py'", "replace_block": "    return 'ONE'"},
        {"file": "two.py", "lang": "python", "batches": [1],
         "search_block": "THIS DOES NOT EXIST ANYWHERE",
         "replace_block": "irrelevant"},
    ]}))
    assert "failed" in result.lower()
    assert "rolled back" in result.lower()
    # file 1's edit did not survive: the tree is untouched
    assert open(os.path.join(ws, "one.py")).read() == "def hello():\n    return 'one.py'\n"


# --------------------------------------------------------------------------- #
# streaming — chunk assembly and fallback shape
# --------------------------------------------------------------------------- #

def test_delta_batcher_flushes_and_ends(monkeypatch):
    from thinking import llm
    sent = []
    monkeypatch.setattr(llm.stream_logger, "log_assistant_delta",
                        lambda text, phase, start=False: sent.append((text, start)))
    ends = []
    monkeypatch.setattr(llm.stream_logger, "log_assistant_stream_end",
                        lambda phase: ends.append(phase))
    b = llm._DeltaBatcher("execution")
    b.push("x" * 60)                     # over the char threshold → flush
    b.push("tail")
    b.end()
    assert sent[0][0].startswith("x") and sent[0][1] is True
    assert sent[-1][0] == "tail" and sent[-1][1] is False
    assert ends == ["execution"]


# --------------------------------------------------------------------------- #
# checkpoint tools — the model-facing undo surface
# --------------------------------------------------------------------------- #

@needs_git
def test_restore_checkpoint_requires_approval_and_restores(tmp_path):
    from thinking.executor import execute_tool, set_workspace, reset_task_state
    import checkpoints as cp
    ws = _ws_with_files(tmp_path)
    set_workspace(ws)
    reset_task_state()
    snap = cp.manager_for(ws).snapshot("task: baseline")
    open(os.path.join(ws, "one.py"), "w").write("clobbered\n")

    # no approval channel → refused, nothing restored
    res = asyncio.run(execute_tool("restore_checkpoint",
                                   {"checkpoint_id": snap["id"]}))
    assert res.startswith("Error")
    assert open(os.path.join(ws, "one.py")).read() == "clobbered\n"

    async def approve(_q):
        return "yes"
    res = asyncio.run(execute_tool("restore_checkpoint",
                                   {"checkpoint_id": snap["id"]},
                                   ask_user_callback=approve))
    assert res.startswith("Status: restored"), res
    assert "return 'one.py'" in open(os.path.join(ws, "one.py")).read()


# --------------------------------------------------------------------------- #
# write_file files=[] — several files in ONE call
# --------------------------------------------------------------------------- #

def test_write_file_creates_multiple_files_in_one_call(tmp_path):
    from thinking.executor import execute_tool, set_workspace, reset_task_state, touched_files
    ws = os.path.join(str(tmp_path), "p")
    os.makedirs(ws)
    set_workspace(ws)
    reset_task_state()
    res = asyncio.run(execute_tool("write_file", {"files": [
        {"file": "pkg/__init__.py", "content": ""},
        {"file": "pkg/mod.py", "content": "def f():\n    return 1\n"},
        {"file": "tests/test_mod.py", "content": "from pkg.mod import f\n"},
    ]}))
    assert res.startswith("Status: wrote 3 files"), res
    for rel in ("pkg/__init__.py", "pkg/mod.py", "tests/test_mod.py"):
        assert os.path.isfile(os.path.join(ws, rel)), rel
    assert len(touched_files()) == 3


def test_write_file_files_validates_before_writing_any(tmp_path):
    from thinking.executor import execute_tool, set_workspace, reset_task_state
    ws = os.path.join(str(tmp_path), "p2")
    os.makedirs(ws)
    set_workspace(ws)
    reset_task_state()
    res = asyncio.run(execute_tool("write_file", {"files": [
        {"file": "ok.py", "content": "x = 1\n"},
        {"file": "../escape.py", "content": "evil\n"},
    ]}))
    assert res.startswith("Error"), res
    assert not os.path.exists(os.path.join(ws, "ok.py"))   # nothing written


def test_write_file_single_shape_still_works(tmp_path):
    from thinking.executor import execute_tool, set_workspace, reset_task_state
    ws = os.path.join(str(tmp_path), "p3")
    os.makedirs(ws)
    set_workspace(ws)
    reset_task_state()
    res = asyncio.run(execute_tool("write_file",
                                   {"file": "a.py", "content": "pass\n"}))
    assert "created a.py" in res
    assert open(os.path.join(ws, "a.py")).read() == "pass\n"


# --------------------------------------------------------------------------- #
# scratchpad protocol — stripped from every final answer
# --------------------------------------------------------------------------- #

def test_clean_final_answer_strips_scratchpad_and_marker():
    from thinking.orchestrator import clean_final_answer
    raw = ("<scratchpad>\nhypotheses: A, B... B is ruled out by the stack trace\n"
           "</scratchpad>\nFixed the null check in parse().\n\n"
           "- api.py: guarded the None case\n- verified: pytest -x passed\n"
           "# Execution Complete\n")
    out = clean_final_answer(raw)
    assert "scratchpad" not in out.lower()
    assert "hypotheses" not in out
    assert "Execution Complete" not in out
    assert "Fixed the null check" in out
    # an unclosed scratchpad (model got cut off) is stripped to the end
    assert "secret" not in clean_final_answer("done\n<scratchpad>secret")
    # a reply that is ONLY scratchpad still returns something
    assert clean_final_answer("<scratchpad>x</scratchpad>").strip() != ""


# --------------------------------------------------------------------------- #
# prompt contracts — the instructions the loop depends on exist
# --------------------------------------------------------------------------- #

def test_prompts_carry_the_behavioural_contracts():
    from thinking.prompt_engine import PromptEngine
    execution = PromptEngine.build_output_prompt("", direct=True)
    for needle in ("<reasoning>", "<scratchpad>", "multi_edit", "files=[",
                   "list_checkpoints", "# Execution Complete",
                   "arallel tool calls", "<direct_mode>", "No placeholders"):
        assert needle in execution, needle
    research = PromptEngine.build_thinking_prompt("")
    for needle in ("<reasoning>", "FINDINGS", "find_symbol"):
        assert needle in research, needle
    # the JSON block set and the constants agree (regenerated together)
    from thinking.prompt_loader import build, load_blocks
    load_blocks(refresh=True)
    assert "<reasoning>" in build("research", {"allow_sub_agents": True})


# --------------------------------------------------------------------------- #
# verification — REAL compilation checks (the missing C/C++ layer)
# --------------------------------------------------------------------------- #

def _has(tool):
    return shutil.which(tool) is not None


@pytest.mark.skipif(not (_has("g++") or _has("clang++") or _has("cl")),
                    reason="no C++ compiler installed")
def test_verify_compiles_cpp_and_catches_missing_header(tmp_path):
    from thinking.verify import run_verification
    bad = os.path.join(str(tmp_path), "game.cpp")
    open(bad, "w").write('#include <SFML/Graphics.hpp>\nint main(){return 0;}\n')
    report = asyncio.run(run_verification(str(tmp_path), [bad], setting="auto"))
    # the exact tetris failure: missing library header must FAIL verification
    assert report.ok is False
    assert "game.cpp" in report.feedback()

    good = os.path.join(str(tmp_path), "ok.cpp")
    open(good, "w").write("#include <vector>\nint main(){return 0;}\n")
    report = asyncio.run(run_verification(str(tmp_path), [good], setting="auto"))
    assert report.ok is True
    assert any("g++" in r or "clang" in r or "cl" in r for r in report.ran), report.ran


@pytest.mark.skipif(not _has("node"), reason="node not installed")
def test_verify_checks_js_with_node(tmp_path):
    from thinking.verify import run_verification
    bad = os.path.join(str(tmp_path), "app.js")
    open(bad, "w").write("function broken( {\n")
    report = asyncio.run(run_verification(str(tmp_path), [bad], setting="auto"))
    assert report.ok is False
    assert any("node" in r for r in report.ran)


def test_verify_reports_unchecked_instead_of_fake_verified(tmp_path, monkeypatch):
    """A .cpp touched with NO compiler on the machine must come back as
    'unchecked', never as passed-silently (the old behaviour)."""
    import thinking.verify as V
    monkeypatch.setattr(V, "_first_tool", lambda *names: None)
    f = os.path.join(str(tmp_path), "thing.cpp")
    open(f, "w").write("int main(){return 0;}\n")
    report = asyncio.run(V.run_verification(str(tmp_path), [f], setting="auto"))
    assert report.ok is True                      # not a failure…
    assert "thing.cpp" in report.unchecked        # …but not verified either
    assert "unchecked" in report.summary() or "no checker" in report.summary()


def test_prompt_demands_compilation():
    from thinking.prompt_engine import PromptEngine
    e = PromptEngine.build_output_prompt("", direct=True)
    assert "COMPILE" in e or "compiled" in e.lower()
    assert "-fsyntax-only" in e
