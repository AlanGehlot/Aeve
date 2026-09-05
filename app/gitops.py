"""
Git integration: Aeve's work lands as real commits in the user's repository.

Checkpoints (checkpoints.py) are RECOVERY — invisible, shadow-repo, always on.
This module is HISTORY: when the workspace is a git repository, each completed
task's changes are committed to it, aider-style, scoped to exactly the files
Aeve touched. That is what makes an agent's changes reviewable (`git show`),
bisectable, and revertable with the tools the user already knows.

Deliberately conservative:
* commit only — never push, never reset, never checkout. Publishing and
  history surgery remain human actions (and the shell policy CONFIRMs them).
* only the files Aeve's own tools touched are staged (`git add -- <paths>`),
  so a user's half-finished work sitting in the same tree is never swept into
  an agent commit.
* off with one setting: behaviour.git_auto_commit = false, or per-project via
  AEVE_RULES.md is not consulted — settings own behaviour switches.
"""
from __future__ import annotations

import os
import subprocess
from typing import Dict, List, Optional

from memory.logger import get_logger

logger = get_logger(__name__)

_COMMIT_TRAILER = "Co-authored-by: aeve <aeve@localhost>"


def _run(args: List[str], cwd: str, timeout: float = 30.0) -> subprocess.CompletedProcess:
    return subprocess.run(["git"] + args, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", cwd=cwd,
                          timeout=timeout)


def repo_root(workspace: str) -> Optional[str]:
    """The user's repo root, IF the workspace is inside one."""
    try:
        r = _run(["rev-parse", "--show-toplevel"], workspace)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    root = r.stdout.strip()
    return root or None


def _identity_args(cwd: str) -> List[str]:
    """-c fallbacks so a machine with no git identity can still commit."""
    r = _run(["config", "user.email"], cwd)
    if r.returncode == 0 and r.stdout.strip():
        return []
    return ["-c", "user.name=aeve", "-c", "user.email=aeve@localhost"]


def commit_task(workspace: str, task: str, touched: List[str]) -> Optional[Dict]:
    """
    Commit the touched files with a message derived from the task.

    Returns {"sha", "files"} on success, None when there was nothing to do
    (not a repo, nothing touched, or nothing actually changed).
    Never raises: a git hiccup must not turn a finished task into an error.
    """
    try:
        root = repo_root(workspace)
        if not root or not touched:
            return None

        rels = []
        for p in touched:
            full = os.path.realpath(p)
            rel = os.path.relpath(full, root)
            if not rel.startswith(".."):
                rels.append(rel)
        if not rels:
            return None

        add = _run(["add", "--"] + rels, root)
        if add.returncode != 0:
            logger.warning(f"git add failed: {add.stderr.strip()[:200]}")
            return None

        staged = _run(["diff", "--cached", "--name-only", "--"] + rels, root)
        files = [f for f in (staged.stdout or "").splitlines() if f.strip()]
        if not files:
            # also count files staged as new
            status = _run(["status", "--porcelain", "--"] + rels, root)
            files = [line[3:] for line in (status.stdout or "").splitlines()
                     if line[:2].strip()]
            if not files:
                return None

        first_line = " ".join((task or "change").split())[:72]
        msg = f"aeve: {first_line}\n\n{_COMMIT_TRAILER}"
        commit = _run(_identity_args(root) + [
            "commit", "--no-verify", "-m", msg, "--"] + rels, root)
        if commit.returncode != 0:
            logger.warning(f"git commit failed: "
                           f"{(commit.stderr or commit.stdout).strip()[:200]}")
            return None

        sha = _run(["rev-parse", "--short", "HEAD"], root).stdout.strip()
        logger.info(f"Committed {len(files)} file(s) as {sha}: {first_line!r}")
        return {"sha": sha, "files": files}
    except Exception as e:
        logger.warning(f"auto-commit skipped: {e}")
        return None


def last_aeve_commit(workspace: str) -> Optional[Dict]:
    """Most recent commit authored by an `aeve:` message, if HEAD is one."""
    root = repo_root(workspace)
    if not root:
        return None
    r = _run(["log", "-1", "--format=%h%x00%s"], root)
    if r.returncode != 0 or "\x00" not in (r.stdout or ""):
        return None
    sha, subject = r.stdout.strip().split("\x00", 1)
    if not subject.startswith("aeve: "):
        return None
    return {"sha": sha, "subject": subject}
