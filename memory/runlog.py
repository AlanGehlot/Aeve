"""
The flight recorder.

Everything a run does, in one machine-readable file: run boundaries, routing,
every LLM call with its token counts, every tool call with a result preview,
every phase with its wall time, and — the part nothing else captured — every
API error verbatim.

Why this exists: when a run died with `messages[26].tool_calls[0].function.
arguments must be a valid JSON object string`, that error lived in two places —
a console window that scrolls away, and a screenshot the user had to take of
the UI. `ui_stream.jsonl` couldn't answer either question that mattered
("which call failed, with what history?") because it was designed to *render*
a timeline, not to reconstruct a failure. Diagnosing anything meant asking the
user to screenshot their own terminal.

This file is the alternative: `~/.aeve/logs/runs.jsonl`, append-only JSONL,
every event tagged with a run id, rotated by size. To diagnose a bad run,
read the file — no screenshots, no scrollback archaeology.

Design constraints:
* No heavy imports, no bootstrap import (bootstrap imports memory.logger, and
  this module must be importable from anywhere without a cycle).
* Never raises. A diagnostic that can crash the thing it observes is worse
  than no diagnostic.
* Previews, not payloads. Tool results are truncated hard: the point is "what
  happened", and full artifacts already live in the conversation store.
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Dict, Optional

# The run id lives in a ContextVar, not on the singleton instance. It was
# process-wide instance state reset to "-" by end_run, so two concurrent runs
# shared one id and any event emitted after the reset (a late memory-save, the
# warm thread) was filed under "-" — losing exactly the correlation this file
# exists to provide. A ContextVar is per task/thread context.
_RUN_ID: ContextVar[str] = ContextVar("aeve_run_id", default="-")

MAX_BYTES = 8 * 1024 * 1024      #: rotate at 8MB, keep one .1 backup
PREVIEW = 300                    #: max chars for args/results/details

#: Event kinds that represent a FAILURE worth surfacing in the per-run digest.
#: (A `tool` event is counted too, but only when its `ok` field is False.)
_ERROR_KINDS = {"llm_error", "analyze_error", "fix_error"}
_MAX_RUN_ERRORS = 300            #: cap the in-memory per-run buffer


def _logs_dir() -> Path:
    # Write NEXT TO the perf reports: profiler.py writes perf-*.md to
    # `os.getcwd()/logs`, which is the app's own working dir (e.g. D:\Aeve\logs)
    # -- the folder the user actually opens. The old target, Path.home()/.aeve/
    # logs, was a DIFFERENT location (often a different drive than the app), so
    # runs.jsonl and the per-run error digest were written where nobody looked
    # and no connected folder could reach them. Co-locating them with perf-*.md
    # is the whole point of a flight recorder: findable after a bad run. Falls
    # back to home/.aeve/logs only if the cwd/logs dir can't be made.
    try:
        d = Path(os.getcwd()) / "logs"
        d.mkdir(parents=True, exist_ok=True)
        return d
    except Exception:
        d = Path.home() / ".aeve" / "logs"
        d.mkdir(parents=True, exist_ok=True)
        return d


def _preview(value: Any, limit: int = PREVIEW) -> str:
    if value is None:
        return ""
    text = value if isinstance(value, str) else repr(value)
    # Scrub secrets BEFORE truncation, so a key straddling the cut is still
    # caught. runs.jsonl records task text, tool args and results verbatim —
    # all of which routinely carry credentials. security is stdlib-only, so
    # the lazy import cannot create the cycle this module warns about.
    try:
        from security import redact
        text = redact(text)
    except Exception:
        pass
    text = text.replace("\n", "\\n")
    return text[:limit] + ("…" if len(text) > limit else "")


class RunLog:
    """Singleton JSONL writer. Every event carries the current run id."""

    _instance: Optional["RunLog"] = None
    _instance_lock = threading.Lock()

    def __new__(cls):
        with cls._instance_lock:
            if cls._instance is None:
                inst = super().__new__(cls)
                inst._init()
                cls._instance = inst
            return cls._instance

    def _init(self):
        self._lock = threading.Lock()
        self._seq = 0
        self._errors: Dict[str, list] = {}   # run_id -> [failure events], for the digest
        try:
            self.path = _logs_dir() / "runs.jsonl"
        except Exception:
            self.path = None            # unwritable home dir: log nowhere

    # ------------------------------------------------------------------ write
    def _rotate_if_needed(self):
        try:
            if self.path and self.path.exists() and self.path.stat().st_size > MAX_BYTES:
                backup = self.path.with_suffix(".jsonl.1")
                if backup.exists():
                    backup.unlink()
                os.replace(self.path, backup)
        except OSError:
            pass

    def log(self, kind: str, **fields):
        """Append one event. Swallows every failure by design."""
        if self.path is None:
            return
        run_id = _RUN_ID.get()
        event = {"ts": round(time.time(), 3), "run": run_id,
                 "n": self._seq, "kind": kind}
        event.update(fields)
        try:
            line = json.dumps(event, ensure_ascii=False, default=str)
        except Exception:
            return
        with self._lock:
            self._seq += 1
            # Buffer failures for this run's end-of-run digest (bounded).
            if kind in _ERROR_KINDS or (kind == "tool" and fields.get("ok") is False):
                buf = self._errors.setdefault(run_id, [])
                if len(buf) < _MAX_RUN_ERRORS:
                    buf.append(event)
            self._rotate_if_needed()
            try:
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except OSError:
                pass

    # ------------------------------------------------------------- run bounds
    def start_run(self, task: str, conversation_id: str = "",
                  project_id: str = "", model: str = "") -> str:
        run_id = uuid.uuid4().hex[:8]
        _RUN_ID.set(run_id)
        self.log("run_start", task=_preview(task), conversation=conversation_id,
                 project=project_id, model=model)
        return run_id

    def end_run(self, outcome: str, seconds: float = 0.0,
                stop_reason: str = "", usage: Optional[Dict] = None):
        run_id = _RUN_ID.get()
        self.log("run_end", outcome=outcome, seconds=round(seconds, 2),
                 stop_reason=stop_reason, usage=usage or {})
        self._flush_error_digest(run_id, outcome, seconds)
        _RUN_ID.set("-")

    def _flush_error_digest(self, run_id: str, outcome: str,
                            seconds: float) -> None:
        """Write a small, human-readable per-run digest of just the FAILURES —
        every rate-limit / timeout / unparseable analyze reply / edit that did not
        apply / failed tool — to ~/.aeve/logs/errors-<run>.log. This is the file
        to open after a bad run: no JSONL grepping, no console scrollback. Written
        only when the run actually had failures. Never raises."""
        with self._lock:
            errs = self._errors.pop(run_id, [])
        if not errs or self.path is None:
            return
        try:
            counts: Dict[str, int] = {}
            for e in errs:
                counts[e.get("kind", "?")] = counts.get(e.get("kind", "?"), 0) + 1
            lines = [
                f"# Aeve run {run_id} — {len(errs)} failure event(s)",
                f"outcome={outcome}  seconds={round(seconds, 2)}",
                "by kind: " + ", ".join(f"{k}×{v}" for k, v in sorted(counts.items())),
                "",
            ]
            for e in errs:
                kind = e.get("kind", "?")
                if kind == "llm_error":
                    lines.append(f"[{kind}] phase={e.get('phase','')} "
                                 f"attempt={e.get('attempt',0)}: {e.get('error','')}")
                elif kind == "analyze_error":
                    lines.append(f"[{kind}] {e.get('label','')} model={e.get('model','')} "
                                 f"{e.get('reason','')}: {e.get('detail','')}")
                elif kind == "fix_error":
                    lines.append(f"[{kind}] {e.get('file','')} ({e.get('region','')}) "
                                 f"{e.get('reason','')}: {e.get('detail','')}")
                elif kind == "tool":
                    lines.append(f"[tool-failed] {e.get('name','')} "
                                 f"args={e.get('args','')} -> {e.get('result','')}")
                else:
                    lines.append(f"[{kind}] {e}")
            out = _logs_dir() / f"errors-{run_id}.log"
            with open(out, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        except Exception:
            pass

    # ------------------------------------------------------------ convenience
    def llm_call(self, model: str, phase: str, prompt_tokens: int,
                 completion_tokens: int, cached: int = 0):
        self.log("llm_call", model=model, phase=phase,
                 tokens_in=prompt_tokens, tokens_out=completion_tokens,
                 cached=cached)

    def llm_error(self, phase: str, error: str, attempt: int = 0):
        # Verbatim and generous: this is exactly the record that did not exist
        # when a truncated tool call 400'd every request in a run. 2000 chars
        # keeps the provider's full validation message including the index.
        self.log("llm_error", phase=phase, attempt=attempt,
                 error=_preview(error, 2000))

    def tool(self, name: str, args: Any, result: Any, ok: bool):
        self.log("tool", name=name, ok=ok, args=_preview(args),
                 result=_preview(result))

    def phase(self, name: str, seconds: float, detail: str = ""):
        self.log("phase", name=name, seconds=round(seconds, 2),
                 detail=_preview(detail))


runlog = RunLog()
