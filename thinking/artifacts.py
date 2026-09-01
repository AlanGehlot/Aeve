"""
Artifacts — plans and walkthroughs as documents, not chat messages.

A plan that scrolls past in a chat log is not a plan; it is a paragraph the user
skimmed once and cannot find again. The same text written to a file, listed in a
panel, and carrying an explicit approve/reject decision is a different object:
it survives the turn, it can be reread while the work runs, and the decision
attached to it is a record rather than a message that said "yes".

Two kinds, both produced from data the run already has:

- **implementation_plan** — written BEFORE execution, from the decision the
  research/trade-off phase reached. The user approves it, rejects it, or writes
  a correction, and that answer feeds the existing plan gate. This is the
  cheapest moment to change course: nothing has been spent on execution yet.
- **walkthrough** — written AFTER execution, from what actually happened: files
  touched, verification result, completion verdict. Assembled here rather than
  asked of the model, because "did the tests pass" is a fact the run knows and
  the model would be guessing at.

Storage is a directory per conversation under the app dir, plus an `index.json`
holding the metadata the UI lists. Files are plain markdown on purpose — they
open in any editor, survive Aeve being uninstalled, and are diffable.
"""
from __future__ import annotations

import json
import os
import re
import threading
import tempfile
import uuid
from dataclasses import dataclass, asdict, field
from datetime import datetime
from typing import Any, Dict, List, Optional

try:
    from memory.logger import get_logger
    logger = get_logger(__name__)
except Exception:                                    # pragma: no cover
    import logging
    logger = logging.getLogger(__name__)

PLAN = "implementation_plan"
WALKTHROUGH = "walkthrough"

#: Decisions a plan can carry. PENDING means the gate is still open.
PENDING, APPROVED, REJECTED, CHANGES = "pending", "approved", "rejected", "changes"

_LOCK = threading.RLock()
_SAFE = re.compile(r"[^A-Za-z0-9._-]+")
_SAFE_FILENAME = re.compile(r"^[A-Za-z0-9._-]+\.md$")


def _root() -> str:
    try:
        import bootstrap
        base = str(bootstrap.get_app_dir())
    except Exception:
        base = os.path.join(os.path.expanduser("~"), ".aeve")
    return os.path.join(base, "artifacts")


def _convo_dir(conversation_id: str) -> str:
    safe = _SAFE.sub("-", conversation_id or "default")[:64]
    d = os.path.join(_root(), safe)
    os.makedirs(d, exist_ok=True)
    return d


def _index_path(conversation_id: str) -> str:
    return os.path.join(_convo_dir(conversation_id), "index.json")


def _load_index(conversation_id: str) -> List[Dict[str, Any]]:
    try:
        with open(_index_path(conversation_id), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def _save_index(conversation_id: str, rows: List[Dict[str, Any]]) -> None:
    path = _index_path(conversation_id)
    tmp = None
    try:
        # A direct write could leave index.json truncated after a crash, making
        # every otherwise intact artifact disappear from the UI.
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".index_", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(rows, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        tmp = None
    except OSError as e:
        logger.warning(f"Could not write artifact index: {e}")
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


@dataclass
class Artifact:
    id: str
    kind: str
    title: str
    conversation_id: str
    created: str
    filename: str
    status: str = PENDING
    note: str = ""            # the user's correction, when status == CHANGES
    task: str = ""

    def path(self) -> str:
        # Index metadata is persisted user data. Never let a malformed/manual
        # filename turn an artifact read into an app-data path traversal.
        if not _SAFE_FILENAME.fullmatch(self.filename):
            return ""
        return os.path.join(_convo_dir(self.conversation_id), self.filename)

    def body(self) -> str:
        path = self.path()
        if not path:
            return ""
        try:
            with open(path, encoding="utf-8") as f:
                return f.read()
        except OSError:
            return ""

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["path"] = self.path()
        return d


def write(conversation_id: str, kind: str, title: str, body: str,
          task: str = "", status: str = PENDING) -> Optional[Artifact]:
    """Persist an artifact and register it. Returns None if the disk says no.

    Never raises: an artifact is an aid, and failing a run because a report
    could not be written would be a strictly worse outcome than not having the
    report.
    """
    try:
        # The timestamp alone is NOT unique: a plan and a walkthrough, or two
        # plans from a fast retry, land in the same second and would then share
        # an id — silently overwriting each other's file and index row. The
        # suffix costs six characters and removes the whole class of collision.
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        aid = f"{kind}-{stamp}-{uuid.uuid4().hex[:6]}"
        filename = f"{aid}.md"
        art = Artifact(id=aid, kind=kind, title=title,
                       conversation_id=conversation_id or "default",
                       created=datetime.now().isoformat(timespec="seconds"),
                       filename=filename, status=status, task=task[:400])
        with _LOCK:
            with open(art.path(), "w", encoding="utf-8") as f:
                f.write(body)
            rows = _load_index(art.conversation_id)
            rows = [r for r in rows if r.get("id") != aid]
            rows.append(asdict(art))
            _save_index(art.conversation_id, rows)
        logger.info(f"Artifact written: {art.path()}")
        return art
    except Exception as e:
        logger.warning(f"Could not write {kind} artifact: {e}")
        return None


def listing(conversation_id: str) -> List[Dict[str, Any]]:
    """Newest first, for the UI panel."""
    rows = _load_index(conversation_id)
    rows.sort(key=lambda r: r.get("created", ""), reverse=True)
    return rows


def get(conversation_id: str, artifact_id: str) -> Optional[Artifact]:
    for r in _load_index(conversation_id):
        if r.get("id") == artifact_id:
            try:
                artifact = Artifact(**r)
                return artifact if artifact.path() else None
            except TypeError:
                return None
    return None


def set_decision(conversation_id: str, artifact_id: str, status: str,
                 note: str = "") -> Optional[Artifact]:
    """Record what the user decided, so the plan is a record and not a message."""
    with _LOCK:
        rows = _load_index(conversation_id)
        for r in rows:
            if r.get("id") == artifact_id:
                r["status"] = status
                if note:
                    r["note"] = note[:2000]
                _save_index(conversation_id, rows)
                try:
                    return Artifact(**r)
                except TypeError:
                    return None
    return None


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #

def render_plan(task: str, decision_summary: str,
                matrix: Any = None) -> str:
    """The plan document.

    The body is the decision the model already produced — the prompt
    (<implementation_plan>) is what shapes it into Goal / Open questions /
    Changes / Verification / Risks. Nothing is re-generated here: a second model
    call to reformat text we already have would cost real money to produce the
    same content in a different order.
    """
    lines = [f"# Implementation plan", "",
             f"> [!NOTE]", f"> Approve, reject, or write a correction below. "
             f"Nothing is executed until you do.", "",
             "## Task", "", task.strip(), ""]

    body = (decision_summary or "").strip()
    if body:
        # The model's structured decision, verbatim. If it did not follow the
        # format, the raw decision is still better than an empty template.
        if not re.search(r"(?mi)^#{1,3}\s*(goal|changes|approach)", body):
            lines += ["## Approach", ""]
        lines += [body, ""]

    options = getattr(matrix, "options", None) if matrix is not None else None
    if options:
        lines += ["## Options considered", "",
                  "| # | Option | Trade-off |", "|---|---|---|"]
        rec = getattr(matrix, "recommended_option_index", None)
        for i, o in enumerate(options):
            title = str(getattr(o, "title", "") or f"Option {i+1}")
            desc = str(getattr(o, "description", "") or "").replace("|", "\\|")
            mark = " ✅" if rec == i else ""
            lines.append(f"| {i+1} | {title}{mark} | {desc[:160]} |")
        lines.append("")
    return "\n".join(lines)


def render_walkthrough(task: str, final_summary: str,
                       touched: Optional[List[str]] = None,
                       verify_note: str = "",
                       completion: str = "",
                       commit: str = "") -> str:
    """The after-the-fact document, assembled from run facts.

    Deliberately NOT a second model call. Which files were touched, what the
    checker said and whether the completion check passed are things the run
    knows for certain; asking a model to summarise them would introduce the one
    failure mode a walkthrough exists to prevent — a confident description of
    work that did not happen.
    """
    lines = ["# Walkthrough", "", "## Task", "", task.strip(), "",
             "## What changed", ""]
    if touched:
        for p in touched:
            lines.append(f"- [{os.path.basename(p)}](file:///{p.replace(os.sep, '/')})")
    else:
        lines.append("_No files were modified._")
    lines += ["", "## Summary", "", (final_summary or "").strip() or "_(none)_", ""]

    lines += ["## Evidence", ""]
    if verify_note:
        lines.append(f"- Automated verification: {verify_note}")
    else:
        lines.append("- Automated verification: not run "
                     "(no checker available for these files).")
    if completion:
        lines.append(f"- Completion check: {completion}")
    if commit:
        lines.append(f"- Committed as `{commit}` — `git revert {commit}` undoes it.")
    lines.append("")

    lines += ["## What you should check", "",
              "> [!IMPORTANT]", "> Automated checks prove the code parses and "
              "the tests that exist still pass. They do not prove the change is "
              "the one you wanted.", ""]
    if touched:
        lines.append("- Open the changed files above and confirm the behaviour "
                     "matches what you asked for.")
        lines.append("- Run the app the way a user would; automated checks do "
                     "not click buttons.")
    else:
        lines.append("- Nothing was changed on disk, so there is nothing to "
                     "roll back.")
    return "\n".join(lines)
