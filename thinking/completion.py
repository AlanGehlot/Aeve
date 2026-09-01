"""
The last thing every task run does: check that the task was actually done.

Aeve already verified *edits* — it syntax-checks and builds what it touched. That
answers "does the code I wrote compile", which is not the same question as "did I
do what was asked". A run can compile cleanly and still have implemented two of
the three things requested, or stopped at a ceiling halfway through, and the
reply would read as a success either way. That gap is what this closes.

Three rules keep it cheap and honest:

- **Free when the answer is already known.** If the run reported its own early
  exit, or verification is still failing, the task is not done and no model call
  is needed to establish that. Only a run that *looks* finished is worth paying
  to check.
- **One small call, on the fast model.** The check sees the task, the summary,
  the touched files and the verification result — never the transcript. That is
  a few hundred tokens on the router model, not a re-send of the run.
- **It reports, it does not block.** A completion check that could veto a
  finished run would be a new way for a run to fail. The verdict is appended to
  the reply; deciding what to do with it stays with the user.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any, List, Optional

from memory.logger import get_logger

logger = get_logger(__name__)

DONE = "done"
PARTIAL = "partial"
NOT_DONE = "not_done"
UNKNOWN = "unknown"

#: Markers the orchestrators put in a summary when they stopped early. Their
#: presence settles the question without spending anything.
_EARLY_EXIT_MARKERS = (
    "⚠ Execution stopped",
    "⚠ I hit the step limit",
    "⚠ This turn hit its budget",
    "⚠ Several tool calls failed",
    "⚠ I could not finish",
    "⚠ Verification still failing",
)

_PROMPT = """You are checking whether a coding agent finished the job it was given.

TASK IT WAS ASKED TO DO:
%(task)s

WHAT IT REPORTED WHEN IT FINISHED:
%(summary)s

FILES IT CHANGED: %(files)s
AUTOMATED VERIFICATION: %(verify)s

Answer in exactly this format, nothing else:
STATUS: done|partial|not_done
MISSING: one short line naming what is still missing, or - if nothing is

Judge only against what the task asked for. Extra polish it did not ask for is
not "missing". If the report clearly covers every part of the request, say done.
"""

_STATUS_RE = re.compile(r"STATUS:\s*(done|partial|not_done|not done)", re.I)
_MISSING_RE = re.compile(r"MISSING:\s*(.+)", re.I)


@dataclass
class CompletionReport:
    status: str = UNKNOWN
    missing: str = ""
    checked: bool = False          # False when no judgement was made at all

    @property
    def ok(self) -> bool:
        return self.status == DONE

    def line(self) -> str:
        """One line to append to the user-visible reply, or "" for silence."""
        if not self.checked or self.status == UNKNOWN:
            return ""
        if self.status == DONE:
            return "✓ Task complete — every part of the request is covered."
        label = ("⚠ Task only partly done" if self.status == PARTIAL
                 else "⚠ Task NOT complete")
        detail = self.missing.strip() or "some of the request was not carried out"
        return f"{label} — {detail}\nAsk me to continue and I'll finish it."


def _looks_incomplete(summary: str) -> bool:
    return any(m in (summary or "") for m in _EARLY_EXIT_MARKERS)


async def check_completion(task: str, final_summary: str,
                           touched: Optional[List[str]] = None,
                           verify_note: str = "",
                           config: Any = None, budget: Any = None,
                           cancel: Any = None) -> CompletionReport:
    """Decide whether `task` was actually accomplished. Never raises."""
    if config is not None and not getattr(config, "completion_check", True):
        return CompletionReport(checked=False)
    if cancel is not None and getattr(cancel, "cancelled", False):
        # The user stopped it. "Did you finish?" answers itself, and nagging
        # about an interrupted run is noise.
        return CompletionReport(checked=False)

    # --- free verdicts ----------------------------------------------------- #
    if _looks_incomplete(final_summary):
        logger.info("Completion check: run reported its own early exit.")
        return CompletionReport(
            status=NOT_DONE, checked=True,
            missing="the run stopped early — see the warning above")

    model = getattr(config, "router_model", None) if config else None
    if not model:
        return CompletionReport(checked=False)

    files = ", ".join(os.path.basename(p) for p in (touched or [])[:12]) or "(none)"
    prompt = _PROMPT % {
        "task": (task or "")[:1500],
        "summary": (final_summary or "")[:2500],
        "files": files,
        "verify": verify_note or "(not run)",
    }

    try:
        from thinking.llm import acompletion
        resp = await acompletion(
            model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.0, max_tokens=80)
    except Exception as e:
        # A failed check must never turn a successful run into a failure.
        logger.warning(f"Completion check skipped: {e}")
        return CompletionReport(checked=False)

    if budget is not None:
        try:
            budget.record(model, resp, phase="completion")
        except Exception:
            pass

    text = (resp.choices[0].message.content or "").strip()
    m = _STATUS_RE.search(text)
    if not m:
        logger.warning(f"Completion check returned an unparseable verdict: {text[:120]!r}")
        return CompletionReport(checked=False)

    raw = m.group(1).lower().replace(" ", "_")
    status = {"done": DONE, "partial": PARTIAL, "not_done": NOT_DONE}.get(raw, UNKNOWN)
    missing = ""
    mm = _MISSING_RE.search(text)
    if mm:
        missing = mm.group(1).strip()
        if missing in ("-", "--", "none", "None", "n/a"):
            missing = ""
    logger.info(f"Completion check: {status}{(' — ' + missing) if missing else ''}")
    return CompletionReport(status=status, missing=missing, checked=True)
