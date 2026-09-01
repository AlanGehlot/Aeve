"""
Durable run state: an interrupted task can be RESUMED, not just restarted.

Cancel or crash mid-task used to discard the run: the conversation survived,
but the research findings, the chosen approach and the work already done were
gone, and "try again" re-paid all of it from the top.

The engine now journals the run's position to `<workspace>/.aeve/run_state.json`
at phase boundaries and every few execution steps: the task, the architectural
decision (the expensive part), the files already touched, and a short tail of
the tool log. On a clean finish the file is cleared; if it survives, the last
run did not finish, and `/resume` (or the UI's Resume button) starts a NEW
direct-mode execution seeded with that context — research and trade-off are
not re-run, and the model is told exactly what was already done.

This is deliberately state-summary resume, not transcript replay: replaying a
half-poisoned transcript resumes the *confusion* too. The decision + touched
files + tool tail is the part worth money.
"""
from __future__ import annotations

import json
import os
import time
from typing import Any, Dict, List, Optional

from memory.logger import get_logger

logger = get_logger(__name__)

_FILE = "run_state.json"
#: how many recent tool actions to carry into a resume
_TOOL_TAIL = 20


def _path(workspace: str) -> str:
    return os.path.join(workspace, ".aeve", _FILE)


#: Markers resume_prompt() appends after the original task. Used to cut the task
#: back out when peeling a wrapper.
_RESUME_SECTIONS = ("\n\nAPPROACH ALREADY DECIDED", "\n\nFILES ALREADY MODIFIED",
                    "\n\nLAST ACTIONS BEFORE", "\n\nIt stopped during the")


def clean_task(task: str) -> str:
    """The real original task, with any nested RESUME wrapper peeled off.

    A resumed run executes with resume_prompt() as its task; if THAT run is then
    interrupted and its task stored verbatim, the next resume wraps the wrapper,
    and the prompt balloons ("RESUME… ORIGINAL TASK: RESUME… ORIGINAL TASK: …").
    Storing the peeled task instead keeps resume idempotent. Bounded loop so a
    malformed value can never spin."""
    t = (task or "").strip()
    for _ in range(12):
        if not (t.startswith("RESUME an interrupted task") and "ORIGINAL TASK:" in t):
            break
        inner = t.split("ORIGINAL TASK:", 1)[1].lstrip("\n")
        for marker in _RESUME_SECTIONS:
            idx = inner.find(marker)
            if idx != -1:
                inner = inner[:idx]
        t = inner.strip()
    return t


def save(workspace: str, state: Dict[str, Any]) -> None:
    """Best-effort atomic write; called from inside the run, must never raise."""
    try:
        path = _path(workspace)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        state = {**state, "updated_at": time.time()}
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, default=str)
        os.replace(tmp, path)
    except Exception as e:
        logger.debug(f"run_state save skipped: {e}")


def load(workspace: str) -> Optional[Dict[str, Any]]:
    try:
        with open(_path(workspace), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def clear(workspace: str) -> None:
    try:
        os.remove(_path(workspace))
    except OSError:
        pass


def interrupted(workspace: str) -> Optional[Dict[str, Any]]:
    """The resumable state of the last run, if it did not finish cleanly."""
    state = load(workspace)
    if state and state.get("phase") not in ("done", None):
        return state
    return None


class RunStateWriter:
    """The engine's handle: cheap incremental updates during one run."""

    def __init__(self, workspace: str, task: str, conversation_id: str = "",
                 project_id: str = ""):
        self.workspace = workspace
        self.state: Dict[str, Any] = {
            "task": clean_task(task),          # never store a nested resume wrapper
            "conversation_id": conversation_id,
            "project_id": project_id,
            "started_at": time.time(),
            "phase": "starting",
            "decision": "",
            "touched_files": [],
            "tool_tail": [],
            "steps_done": 0,
        }
        save(workspace, self.state)

    def phase(self, name: str, decision: str = None) -> None:
        self.state["phase"] = name
        if decision is not None:
            self.state["decision"] = decision
        save(self.workspace, self.state)

    def progress(self, touched: List[str] = None, tool: str = None,
                 steps_done: int = None) -> None:
        if touched is not None:
            self.state["touched_files"] = touched[-50:]
        if tool:
            tail = self.state.setdefault("tool_tail", [])
            tail.append(tool[:200])
            del tail[:-_TOOL_TAIL]
        if steps_done is not None:
            self.state["steps_done"] = steps_done
        save(self.workspace, self.state)

    def done(self) -> None:
        clear(self.workspace)


# ---- live hookup for the executor -----------------------------------------
from contextvars import ContextVar

_ACTIVE: ContextVar = ContextVar("aeve_run_state", default=None)


def activate(writer: Optional["RunStateWriter"]) -> None:
    _ACTIVE.set(writer)


def note_tool(description: str) -> None:
    """Called by the executor after each tool: keeps the resumable tail warm.
    No-op when no run-state journal is active (chat/ask turns, tests)."""
    writer = _ACTIVE.get()
    if writer is None:
        return
    try:
        writer.progress(tool=description)
    except Exception:
        pass


def resume_prompt(state: Dict[str, Any]) -> str:
    """The seeded task text a resumed run executes with."""
    lines = [
        "RESUME an interrupted task. Do NOT start over — continue from where "
        "it stopped.",
        "",
        f"ORIGINAL TASK:\n{clean_task(state.get('task', ''))}",
    ]
    decision = (state.get("decision") or "").strip()
    if decision:
        lines += ["", "APPROACH ALREADY DECIDED (research/trade-off already "
                      "done — follow it, do not re-research):", decision]
    touched = state.get("touched_files") or []
    if touched:
        lines += ["", "FILES ALREADY MODIFIED by the interrupted run:",
                  *(f"  - {t}" for t in touched[:30])]
    tail = state.get("tool_tail") or []
    if tail:
        lines += ["", "LAST ACTIONS BEFORE THE INTERRUPTION (most recent last):",
                  *(f"  {t}" for t in tail[-12:])]
    lines += ["", f"It stopped during the {state.get('phase', '?')} phase after "
                  f"{state.get('steps_done', 0)} step(s). Read the current state "
                  f"of the files above first — some of the work may already be "
                  f"applied — then finish the task."]
    return "\n".join(lines)
