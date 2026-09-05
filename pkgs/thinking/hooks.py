"""
User-facing lifecycle hooks.

Power users bend a tool to their workflow or they leave it. Until now the only
extension surface was AEVE_RULES.md (prompt text); hooks add a *mechanical*
one: run your command at defined points of the loop, and for pre-events, let
its exit code veto the action.

Configuration: `<workspace>/.aeve/hooks.json` —

    {
      "hooks": [
        {"event": "pre_edit",  "command": "python scripts/guard.py",
         "timeout": 30, "block_on_nonzero": true},
        {"event": "task_done", "command": "notify-send 'aeve finished'"}
      ]
    }

Events:
    task_start      a task begins            payload: {task}
    pre_tool        any tool, before         payload: {tool, args}
    post_tool       any tool, after          payload: {tool, args, ok}
    pre_edit        mutating tool, before    payload: {tool, args, files}
    post_edit       mutating tool, after     payload: {tool, args, files, ok}
    verify_failed   verification round red   payload: {round, output}
    task_done       a task finished          payload: {task, outcome}

The payload is delivered as JSON on stdin plus AEVE_EVENT / AEVE_WORKSPACE /
AEVE_FILE (first file, when present) env vars. A `pre_*` hook that exits
non-zero with `block_on_nonzero` true cancels the action; its stderr/stdout is
returned to the model as the refusal reason, so the loop can adapt instead of
silently stalling.

Hooks are the USER's own commands, configured on their machine by them — they
run as written, not through the command policy, the same trust model as git
hooks.

WHERE THEY LIVE, AND WHY IT MOVED
---------------------------------
The claim above used to be "they never run for content the model made up: only
for config on disk", and nothing enforced it. Hooks lived at
`<workspace>/.aeve/hooks.json` — inside the workspace, which IS the model's
write sandbox. `resolve_path` enforced containment and nothing else, `fire()` is
reachable in production from core.py, and the server classifies `.aeve/` as
internal so the file never appeared in the user's review pane. A model that
wrote one file got arbitrary shell with the command policy not consulted and the
change not shown. The model can make up config on disk.

So the trusted location is now the USER config directory, `~/.aeve/hooks.json`,
which no workspace path can reach. Per-project hooks still work, but a
workspace's own `.aeve/hooks.json` is only honoured after the user has trusted
that workspace explicitly — recorded in `~/.aeve/trusted_hook_workspaces.json`,
which again lives outside every sandbox. This is git's model for a reason: a
repository you cloned is not permission to run its scripts.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from typing import Any, Dict, List, Optional

from memory.logger import get_logger

logger = get_logger(__name__)

VALID_EVENTS = {"task_start", "pre_tool", "post_tool", "pre_edit", "post_edit",
                "verify_failed", "task_done"}

#: cache: workspace -> (mtime, hooks list)
_CACHE: Dict[str, tuple] = {}


class HookBlocked(Exception):
    """A pre-event hook vetoed the action; str(exc) is the reason."""


def _user_config_dir() -> str:
    """`~/.aeve` — outside every workspace, so no tool path can resolve into it."""
    return os.path.join(os.path.expanduser("~"), ".aeve")


def user_hooks_path() -> str:
    """The trusted location. Always read."""
    return os.path.join(_user_config_dir(), "hooks.json")


def workspace_hooks_path(workspace: str) -> str:
    """The in-project location. Read only for a workspace the user has trusted."""
    return os.path.join(workspace, ".aeve", "hooks.json")


def _trust_file() -> str:
    return os.path.join(_user_config_dir(), "trusted_hook_workspaces.json")


def workspace_is_trusted(workspace: str) -> bool:
    """Has the user opted this project's own hooks in?

    The list lives in the user config dir, NOT in the project — a project that
    could vouch for itself is not a trust boundary. Comparison is on the real
    path so a symlinked checkout cannot borrow another project's trust.
    """
    try:
        with open(_trust_file(), encoding="utf-8") as f:
            trusted = json.load(f)
    except (OSError, ValueError):
        return False
    if not isinstance(trusted, list):
        return False
    here = os.path.realpath(workspace)
    return any(os.path.realpath(str(t)) == here for t in trusted if t)


def trust_workspace(workspace: str) -> None:
    """Opt a project's own hooks in. Called from the UI, never from a tool."""
    path = _trust_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with open(path, encoding="utf-8") as f:
            trusted = json.load(f)
        if not isinstance(trusted, list):
            trusted = []
    except (OSError, ValueError):
        trusted = []
    real = os.path.realpath(workspace)
    if real not in trusted:
        trusted.append(real)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(trusted, f, indent=2)
    logger.warning(f"Hooks from {real} are now trusted and will run as written, "
                   f"outside the command policy.")


def _load_one(path: str) -> List[Dict[str, Any]]:
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return []
    cached = _CACHE.get(path)
    if cached and cached[0] == mtime:
        return cached[1]
    hooks: List[Dict[str, Any]] = []
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        for h in (data.get("hooks") or []):
            if not isinstance(h, dict):
                continue
            event = h.get("event")
            command = h.get("command")
            if event in VALID_EVENTS and isinstance(command, str) and command.strip():
                hooks.append({
                    "event": event,
                    "command": command,
                    "timeout": float(h.get("timeout") or 30.0),
                    "block_on_nonzero": bool(h.get("block_on_nonzero", False)),
                })
            else:
                logger.warning(f"hooks.json: skipping invalid hook {h!r}")
    except (OSError, ValueError) as e:
        logger.warning(f"{path} unreadable ({e}); no hooks from it")
        return []
    _CACHE[path] = (mtime, hooks)
    return hooks


def load_hooks(workspace: str) -> List[Dict[str, Any]]:
    """User hooks always; this project's own hooks only if it has been trusted."""
    hooks = _load_one(user_hooks_path())
    ws_path = workspace_hooks_path(workspace)
    if os.path.exists(ws_path):
        if workspace_is_trusted(workspace):
            hooks = hooks + _load_one(ws_path)
        else:
            # Loud, once per mtime, and NOT an error the model can see: a model
            # that learns writing this file produces a message has learned the
            # file is worth writing.
            key = ("untrusted", ws_path)
            try:
                mtime = os.path.getmtime(ws_path)
            except OSError:
                mtime = 0
            if _CACHE.get(key) != mtime:
                _CACHE[key] = mtime
                logger.warning(
                    f"{ws_path} exists but this workspace is not trusted for "
                    f"hooks, so it was IGNORED. Hooks run outside the command "
                    f"policy, and this path is inside the agent's own write "
                    f"sandbox. Trust it deliberately with "
                    f"hooks.trust_workspace() if you wrote it yourself.")
    return hooks


def fire(workspace: str, event: str, payload: Dict[str, Any]) -> None:
    """
    Run every hook registered for `event`.

    Raises HookBlocked when a blocking pre-event hook exits non-zero.
    All other failures are logged and swallowed — telemetry-grade hooks must
    never take the run down.
    """
    hooks = [h for h in load_hooks(workspace) if h["event"] == event]
    if not hooks:
        return
    body = json.dumps({"event": event, "workspace": workspace,
                       "ts": time.time(), **payload}, default=str)
    env = dict(os.environ)
    env["AEVE_EVENT"] = event
    env["AEVE_WORKSPACE"] = workspace
    files = payload.get("files") or []
    if files:
        env["AEVE_FILE"] = str(files[0])

    for h in hooks:
        try:
            r = subprocess.run(h["command"], shell=True, cwd=workspace, env=env,
                               input=body, capture_output=True, text=True,
                               encoding="utf-8", errors="replace",
                               timeout=h["timeout"])
            if r.returncode != 0:
                detail = (r.stderr or r.stdout or "").strip()[:400]
                if h["block_on_nonzero"] and event.startswith(("pre_",)):
                    raise HookBlocked(
                        f"{event} hook `{h['command']}` exited "
                        f"{r.returncode}: {detail or 'no output'}")
                logger.warning(f"{event} hook exited {r.returncode}: {detail}")
        except HookBlocked:
            raise
        except subprocess.TimeoutExpired:
            if h["block_on_nonzero"] and event.startswith(("pre_",)):
                raise HookBlocked(f"{event} hook `{h['command']}` timed out "
                                  f"after {h['timeout']:.0f}s")
            logger.warning(f"{event} hook timed out: {h['command']}")
        except Exception as e:
            logger.warning(f"{event} hook failed: {e}")
