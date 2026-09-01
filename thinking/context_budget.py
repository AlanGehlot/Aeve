"""Bound the ReAct message history so a long run cannot outgrow the context window.

The loop appends a tool call and its (often large) result every step, so input
tokens grow monotonically — a real run hit ~496k tokens for one task. That
overflows a hosted model's budget and is fatal on a local model with an 8-32k
window. There was a budget that MEASURED this growth and nothing that BOUNDED it.

This elides the CONTENT of the oldest, largest tool results to a short stub once
the history crosses a character budget, keeping the most recent results in full.
It never removes a message and never touches `tool_calls`, so the
tool_call <-> tool_result pairing every provider requires stays intact — it only
drops text the model has already read and acted on. The system prompt and the
first user message (the task) are never touched.

Character-based on purpose: no tokenizer dependency, and ~4 chars/token is close
enough to keep the prompt off the ceiling. Tune per run with
ModelConfig.max_context_chars (lower it for a small local model).
"""
from __future__ import annotations

from typing import Any, Dict, List

#: ~40k tokens. Comfortably under a hosted window and a hard stop on the runaway
#: case; small-context local models should lower it via max_context_chars.
DEFAULT_MAX_CHARS = 160_000
#: most recent tool results always kept in full - the model needs its latest reads
KEEP_RECENT = 3
#: below this a result is not worth eliding (the stub would save little)
MIN_ELIDE = 300


def _clen(m: Dict[str, Any]) -> int:
    c = m.get("content")
    return len(c) if isinstance(c, str) else 0


def budget_chars(config: Any) -> int:
    try:
        v = int(getattr(config, "max_context_chars", 0) or 0)
    except (TypeError, ValueError):
        v = 0
    return v if v > 0 else DEFAULT_MAX_CHARS


def _protected(messages: List[Dict[str, Any]]) -> set:
    """Indices never trimmed: every leading system message, and the first user
    message (the task itself)."""
    keep = set()
    for i, m in enumerate(messages):
        if m.get("role") == "system":
            keep.add(i)
    for i, m in enumerate(messages):
        if m.get("role") == "user":
            keep.add(i)
            break
    return keep


def compact_messages(messages: List[Dict[str, Any]], config: Any = None) -> List[Dict[str, Any]]:
    """Return the messages bounded to the character budget, or the same list
    unchanged when it already fits. Two stages: elide OLD tool-result text to a
    stub, then - only if a small budget still overflows - truncate any remaining
    oversized content to head+tail. The system prompt and the task are never
    touched, no message is removed, and `tool_calls` are untouched, so provider
    pairing stays valid. Best-effort; never raises."""
    try:
        if not messages:
            return messages
        max_chars = budget_chars(config)
        total = sum(_clen(m) for m in messages)

        out = [dict(m) for m in messages]        # shallow copy; don't mutate caller dicts
        protected = _protected(out)
        elided = 0

        # Stage 1 - elide the CONTENT of old tool results (all but the last KEEP_RECENT).
        # The exact text is parked on the run blackboard FIRST and the stub carries
        # the key, so the model can read it back verbatim instead of re-running the
        # tool -- this is the "re-hydration" that was claimed but never wired for this
        # path. (The previous version fired a detached LLM summary of the band whose
        # result was then logged and discarded: it preserved nothing and burned a
        # model call on every single compaction.)
        # CRITICAL: only elide when the history is ACTUALLY over budget, and stop
        # the moment it fits again. The old code elided every old tool result
        # unconditionally -- so on a short run nowhere near the budget, a file the
        # model had just read (and still needed in order to edit it) was replaced
        # with a stub after two more steps, the model re-read it, that got elided
        # too, and the run died in a "the system keeps eliding" loop on a 1.5 KB
        # file. Eliding is a LAST RESORT for a genuinely huge history, not routine
        # housekeeping. Oldest results go first; recent reads (KEEP_RECENT) never.
        if total > max_chars:
            tool_ix = [i for i, m in enumerate(out) if m.get("role") == "tool"]
            board = None
            try:
                from thinking.executor import _blackboard
                board = _blackboard()
            except Exception:
                board = None
            import hashlib
            for i in (tool_ix[:-KEEP_RECENT] if len(tool_ix) > KEEP_RECENT else []):
                if total <= max_chars:
                    break                     # fits now -- stop eliding
                c = out[i].get("content")
                if isinstance(c, str) and len(c) > MIN_ELIDE:
                    name = out[i].get("name") or "tool"
                    stub = (f"[earlier {name} output ({len(c)} chars) elided to save tokens; "
                            f"re-run the tool if you need the exact text again]")
                    if board is not None:
                        try:
                            key = f"elided_{name}_{hashlib.md5(c.encode('utf-8', 'ignore')).hexdigest()[:8]}"
                            board[key] = c
                            stub = (f"[earlier {name} output ({len(c)} chars) elided to save tokens; "
                                    f"read it back verbatim with "
                                    f"aeve_blackboard(action=\"read\", key=\"{key}\")]")
                        except Exception:
                            pass
                    total -= (len(c) - len(stub))
                    out[i]["content"] = stub
                    elided += 1

        # Stage 2 — still over (a small local window, or the RECENT results alone
        # exceed it): truncate any remaining oversized content to head+tail, cap
        # halving until it fits or hits a floor. Recent results lose their middle
        # but keep their start and end.
        cap = 12000
        while total > max_chars and cap >= 1000:
            for i, m in enumerate(out):
                if i in protected or total <= max_chars:
                    continue
                c = m.get("content")
                if isinstance(c, str) and len(c) > cap:
                    half = cap // 2
                    new = f"{c[:half]}\n… [{len(c) - cap} chars elided to fit context] …\n{c[-half:]}"
                    if len(new) < len(c):
                        total -= (len(c) - len(new))
                        out[i]["content"] = new
                        elided += 1
            cap //= 2

        if elided:
            try:
                from memory.logger import get_logger
                get_logger(__name__).info(
                    f"context compaction: trimmed {elided} message(s) to fit "
                    f"~{max_chars} chars (history was over budget).")
            except Exception:
                pass
        return out
    except Exception:
        return messages
