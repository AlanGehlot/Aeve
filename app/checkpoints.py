"""
Checkpoints: every change Aeve makes is undoable.

The biggest trust gap a coding agent has is not "will it write good code", it
is "what happens when it writes bad code". Until now an Aeve edit was
permanent: no checkpoint, no undo, no rollback — the one failure mode a coding
agent must survive (making a bad change) had no recovery story.

Design: a SHADOW git repository. Its GIT_DIR lives under
`<workspace>/.aeve/checkpoints/git`, its work-tree IS the project, and its
index is private — so it never touches, and is never confused by, the user's
own `.git`. Snapshots are cheap full-tree commits (unchanged blobs are shared,
a no-op snapshot writes nothing new); restore is a tree checkout plus a
precise removal of files created since, computed from the diff rather than a
wildcard clean, so nothing outside the recorded change set is ever deleted.

Why not the user's own git: their repo may not exist, may have a dirty state
they curated, and auto-committing to it uninvited conflates *recovery* (this
module) with *history* (gitops.py, opt-out auto-commit). The shadow repo is
pure recovery: invisible until needed, safe to delete at any time.

When git itself is missing, a copy-based fallback store covers the files Aeve
touches (not the whole tree), so undo still works — just with a narrower net.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from typing import Dict, List, Optional

from memory.logger import get_logger

logger = get_logger(__name__)

#: throttle between automatic snapshots, seconds. A batch of tool calls in one
#: assistant turn coalesces into one checkpoint instead of five.
AUTO_SNAPSHOT_INTERVAL = 5.0

#: paths the shadow repo must never track (its own dir first). The project's
#: own .gitignore is ALSO honoured, because the work-tree is the project.
_EXCLUDES = [
    ".aeve/", ".git/", ".hg/", ".svn/",
    ".venv/", "venv/", "env/", "node_modules/", "__pycache__/", "*.pyc",
    ".pytest_cache/", ".mypy_cache/", ".ruff_cache/", ".tox/",
    "dist/", "build/", "*.egg-info/", ".idea/", ".vscode/",
    "*.db-wal", "*.db-shm",
]

_TASK_LABEL_PREFIX = "task: "


def _git_available() -> bool:
    return shutil.which("git") is not None


class CheckpointError(RuntimeError):
    pass


class GitShadowStore:
    """Checkpoints as commits in a private git repo whose work-tree is the
    project. All plumbing commands, so user hooks/signing/config never run."""

    def __init__(self, workspace: str):
        self.workspace = os.path.realpath(workspace)
        self.dir = os.path.join(self.workspace, ".aeve", "checkpoints")
        self.git_dir = os.path.join(self.dir, "git")
        self._lock = threading.Lock()
        self._last_auto = 0.0

    # ------------------------------------------------------------------ infra
    def _env(self) -> Dict[str, str]:
        env = dict(os.environ)
        env.update({
            "GIT_DIR": self.git_dir,
            "GIT_WORK_TREE": self.workspace,
            "GIT_INDEX_FILE": os.path.join(self.git_dir, "aeve_index"),
            "GIT_AUTHOR_NAME": "aeve", "GIT_AUTHOR_EMAIL": "aeve@localhost",
            "GIT_COMMITTER_NAME": "aeve", "GIT_COMMITTER_EMAIL": "aeve@localhost",
            # never pick up the user's global/system config or hooks
            "GIT_CONFIG_NOSYSTEM": "1",
            "HOME": self.git_dir,          # hides ~/.gitconfig from the shadow
        })
        return env

    def _git(self, args: List[str], check: bool = True,
             timeout: float = 60.0) -> subprocess.CompletedProcess:
        r = subprocess.run(["git"] + args, capture_output=True, text=True,
                           encoding="utf-8", errors="replace",
                           cwd=self.workspace, env=self._env(), timeout=timeout)
        if check and r.returncode != 0:
            raise CheckpointError(
                f"git {' '.join(args[:2])} failed: {(r.stderr or r.stdout).strip()[:400]}")
        return r

    def ensure(self) -> None:
        if os.path.isdir(os.path.join(self.git_dir, "objects")):
            return
        os.makedirs(self.git_dir, exist_ok=True)
        self._git(["init", "--quiet"])
        # config INSIDE the shadow git dir only
        self._git(["config", "core.autocrlf", "false"])   # snapshot bytes as-is
        self._git(["config", "core.safecrlf", "false"])
        self._git(["config", "gc.auto", "0"])             # no surprise gc pauses
        self._git(["config", "core.excludesFile",
                   os.path.join(self.dir, "exclude")])
        with open(os.path.join(self.dir, "exclude"), "w", encoding="utf-8") as f:
            f.write("\n".join(_EXCLUDES) + "\n")

    # -------------------------------------------------------------- snapshots
    def snapshot(self, label: str,
                 force_paths: Optional[List[str]] = None) -> Optional[Dict]:
        """
        Commit the current tree state. Returns the checkpoint dict, or None
        when nothing changed since the last snapshot (no empty commits).

        `force_paths` are files Aeve itself touched: added with `-f` so a path
        the project's .gitignore hides is still recoverable once Aeve edits it.
        """
        with self._lock:
            self.ensure()
            self._git(["add", "-A", "--", "."], check=False)
            for p in (force_paths or []):
                rp = os.path.relpath(os.path.realpath(p), self.workspace)
                if not rp.startswith(".."):
                    self._git(["add", "-f", "--", rp], check=False)

            tree = self._git(["write-tree"]).stdout.strip()
            head = self._rev("HEAD")
            if head:
                head_tree = self._rev("HEAD^{tree}")
                if head_tree == tree:
                    return None                      # byte-identical: no commit
            args = ["commit-tree", tree, "-m", label or "checkpoint"]
            if head:
                args[2:2] = ["-p", head]
            commit = self._git(args).stdout.strip()
            self._git(["update-ref", "HEAD", commit])
            self._last_auto = time.monotonic()
            logger.info(f"Checkpoint {commit[:10]}: {label!r}")
            return {"id": commit, "label": label, "ts": time.time()}

    def maybe_snapshot(self, label: str,
                       force_paths: Optional[List[str]] = None) -> Optional[Dict]:
        """Throttled snapshot for the pre-mutation hook: one per tool BATCH,
        not one per tool call."""
        if time.monotonic() - self._last_auto < AUTO_SNAPSHOT_INTERVAL:
            return None
        return self.snapshot(label, force_paths=force_paths)

    def _rev(self, ref: str) -> Optional[str]:
        r = self._git(["rev-parse", "--verify", "--quiet", ref], check=False)
        out = r.stdout.strip()
        return out if r.returncode == 0 and out else None

    # ------------------------------------------------------------------ query
    def list(self, limit: int = 30) -> List[Dict]:
        self.ensure()
        r = self._git(["log", f"--format=%H%x00%ct%x00%s", f"-{max(1, limit)}"],
                      check=False)
        out = []
        for line in (r.stdout or "").splitlines():
            parts = line.split("\x00")
            if len(parts) == 3:
                out.append({"id": parts[0], "ts": int(parts[1]),
                            "label": parts[2],
                            "is_task_start": parts[2].startswith(_TASK_LABEL_PREFIX)})
        return out

    def diff_names(self, checkpoint_id: str) -> List[Dict]:
        """What restoring `checkpoint_id` would change, vs the tree right now."""
        with self._lock:
            self.ensure()
            self._git(["add", "-A", "--", "."], check=False)
            r = self._git(["diff", "--cached", "--name-status", checkpoint_id],
                          check=False)
        out = []
        for line in (r.stdout or "").splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                out.append({"status": parts[0][:1], "path": parts[-1]})
        return out

    # ---------------------------------------------------------------- restore
    def restore(self, checkpoint_id: str) -> Dict:
        """
        Put the work-tree back to `checkpoint_id`.

        The state being replaced is snapshotted first, so a restore is itself
        undoable (redo = restore that snapshot). Files created after the
        checkpoint are removed by NAME, from the recorded diff — never by a
        wildcard clean — so nothing the checkpoint system has not seen can be
        deleted by it.
        """
        with self._lock:
            self.ensure()
            target = self._rev(checkpoint_id + "^{commit}")
            if not target:
                raise CheckpointError(f"no checkpoint {checkpoint_id!r}")

            # 1. save the current state so the restore can be undone
            self._git(["add", "-A", "--", "."], check=False)
            tree = self._git(["write-tree"]).stdout.strip()
            head = self._rev("HEAD")
            pre = None
            if head is None or self._rev("HEAD^{tree}") != tree:
                args = ["commit-tree", tree, "-m", "before restore"]
                if head:
                    args[2:2] = ["-p", head]
                pre = self._git(args).stdout.strip()
                self._git(["update-ref", "HEAD", pre])
            else:
                pre = head

            # 2. files that exist now but not in the target: delete by name
            added = self._git(["diff", "--name-only", "--diff-filter=A",
                               target, pre], check=False).stdout.splitlines()
            deleted = []
            for rel in [a.strip() for a in added if a.strip()]:
                full = os.path.realpath(os.path.join(self.workspace, rel))
                if os.path.commonpath([self.workspace, full]) == self.workspace and os.path.isfile(full):
                    try:
                        os.remove(full)
                        deleted.append(rel)
                    except OSError as e:
                        logger.warning(f"restore: could not remove {rel}: {e}")

            # 3. write every file of the target tree back into the work-tree
            self._git(["read-tree", target])
            self._git(["checkout-index", "-a", "-f"])

            # 4. record the restore as its own checkpoint (advances history —
            #    undo/redo both stay reachable, nothing is ever rewound away)
            self._git(["add", "-A", "--", "."], check=False)
            tree_after = self._git(["write-tree"]).stdout.strip()
            note = self._git(["commit-tree", tree_after, "-p", pre, "-m",
                              f"restore {target[:10]}"]).stdout.strip()
            self._git(["update-ref", "HEAD", note])
            self._last_auto = 0.0        # next mutation snapshots immediately

            changed = self._git(["diff", "--name-only", pre, note],
                                check=False).stdout.splitlines()
            logger.info(f"Restored checkpoint {target[:10]} "
                        f"({len(changed)} file(s), {len(deleted)} removed)")
            return {"restored": target, "undo_of_restore": pre,
                    "files_changed": [c for c in changed if c.strip()],
                    "files_removed": deleted}


class CopyStore:
    """
    Fallback when git is not installed: per-file copies of everything Aeve is
    about to touch. Narrower than the shadow repo (only touched files, so a
    restore cannot remove files created by shell commands) but it keeps undo
    alive on a bare machine.
    """

    def __init__(self, workspace: str):
        self.workspace = os.path.realpath(workspace)
        self.dir = os.path.join(self.workspace, ".aeve", "checkpoints", "files")
        self.manifest = os.path.join(self.workspace, ".aeve", "checkpoints",
                                     "manifest.jsonl")
        self._lock = threading.Lock()
        self._last_auto = 0.0

    def ensure(self):
        os.makedirs(self.dir, exist_ok=True)

    def snapshot(self, label: str, force_paths: Optional[List[str]] = None) -> Optional[Dict]:
        with self._lock:
            self.ensure()
            cid = f"cp_{int(time.time() * 1000):x}"
            saved = []
            for p in (force_paths or []):
                full = os.path.realpath(p)
                try:
                    if os.path.commonpath([self.workspace, full]) != self.workspace:
                        continue
                except ValueError:
                    continue
                rel = os.path.relpath(full, self.workspace)
                if rel.startswith(".."):
                    continue
                entry = {"path": rel, "existed": os.path.isfile(full)}
                if entry["existed"]:
                    dst = os.path.join(self.dir, cid, rel)
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.copy2(full, dst)
                saved.append(entry)
            if not saved:
                return None
            rec = {"id": cid, "label": label, "ts": time.time(), "files": saved}
            with open(self.manifest, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")
            self._last_auto = time.monotonic()
            return {"id": cid, "label": label, "ts": rec["ts"]}

    def maybe_snapshot(self, label: str, force_paths: Optional[List[str]] = None):
        if time.monotonic() - self._last_auto < AUTO_SNAPSHOT_INTERVAL:
            return None
        return self.snapshot(label, force_paths=force_paths)

    def _records(self) -> List[Dict]:
        out = []
        try:
            with open(self.manifest, encoding="utf-8") as f:
                for line in f:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        pass
        except OSError:
            pass
        return out

    def list(self, limit: int = 30) -> List[Dict]:
        recs = self._records()[-limit:][::-1]
        return [{"id": r["id"], "ts": int(r["ts"]), "label": r.get("label", ""),
                 "is_task_start": str(r.get("label", "")).startswith(_TASK_LABEL_PREFIX)}
                for r in recs]

    def diff_names(self, checkpoint_id: str) -> List[Dict]:
        rec = next((r for r in self._records() if r["id"] == checkpoint_id), None)
        if not rec:
            return []
        return [{"status": "M" if e["existed"] else "A", "path": e["path"]}
                for e in rec.get("files", [])]

    def restore(self, checkpoint_id: str) -> Dict:
        with self._lock:
            recs = self._records()
            idx = next((i for i, r in enumerate(recs) if r["id"] == checkpoint_id), None)
            if idx is None:
                raise CheckpointError(f"no checkpoint {checkpoint_id!r}")
            # replay saved states from NEWEST back to the target, so a file
            # touched several times lands on its state AT the checkpoint
            changed, removed = [], []
            for rec in reversed(recs[idx:]):
                for e in rec.get("files", []):
                    rel = str(e.get("path") or "")
                    try:
                        from security import safe_join, PathNotAllowed
                        full = str(safe_join(self.workspace, rel))
                        src = str(safe_join(os.path.join(self.dir, rec["id"]), rel))
                    except (KeyError, TypeError, ValueError, OSError, PathNotAllowed):
                        logger.warning("restore: skipping malformed checkpoint path")
                        continue
                    if e["existed"] and os.path.isfile(src):
                        os.makedirs(os.path.dirname(full), exist_ok=True)
                        shutil.copy2(src, full)
                        changed.append(e["path"])
                    elif not e["existed"] and os.path.isfile(full):
                        try:
                            os.remove(full)
                            removed.append(e["path"])
                        except OSError:
                            pass
            return {"restored": checkpoint_id, "undo_of_restore": None,
                    "files_changed": sorted(set(changed)),
                    "files_removed": sorted(set(removed))}


# --------------------------------------------------------------------------- #
# Per-workspace accessor
# --------------------------------------------------------------------------- #

_MANAGERS: Dict[str, object] = {}
_MANAGERS_LOCK = threading.Lock()


def manager_for(workspace: str):
    """The checkpoint store for a workspace (shadow git, or copies without git)."""
    root = os.path.realpath(workspace)
    with _MANAGERS_LOCK:
        m = _MANAGERS.get(root)
        if m is None:
            m = GitShadowStore(root) if _git_available() else CopyStore(root)
            _MANAGERS[root] = m
        return m


def task_start_label(task: str) -> str:
    one_line = " ".join((task or "").split())
    return _TASK_LABEL_PREFIX + (one_line[:80] or "(unnamed)")


def last_task_start(workspace: str) -> Optional[Dict]:
    """The most recent task-start checkpoint — what /undo restores."""
    try:
        for cp in manager_for(workspace).list(limit=100):
            if cp.get("is_task_start"):
                return cp
    except Exception as e:
        logger.warning(f"checkpoint list failed: {e}")
    return None
