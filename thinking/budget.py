"""
Run accounting and control: tokens, money, steps, wall clock, cancellation.

Aeve's whole pitch is that it costs less to run than the alternatives, and
until now it could not measure what a single task cost. Every LiteLLM response
carries a `usage` block; nothing read it. This records it, prices it, enforces
ceilings, and gives the caller a way to stop a run in flight.

A run ends for exactly one reason and the reason is recorded, so "the agent
stopped" is never a mystery.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from memory.logger import get_logger

logger = get_logger(__name__)

# USD per 1M tokens (input, output). Approximate and provider-published; used
# for guardrails and reporting, not billing. Unknown models cost 0 and are
# reported as unpriced rather than silently guessed at.
#: Longest-prefix match wins (see price_for). Values are APPROXIMATE, per
#: provider pages; verify before relying on the USD figure for anything but a
#: guardrail. The current-generation families MUST be present: without a match,
#: a model prices at 0, which both zeroes the cost report AND silently disables
#: the max_usd ceiling (0 never exceeds the cap). Keep this current.
PRICES: Dict[str, tuple] = {
    # ---- current generation (approximate; update from provider pricing) ----
    "claude-fable-5":    (15.00, 75.00),
    "claude-mythos-5":   (15.00, 75.00),
    "claude-opus-5":     (15.00, 75.00),
    "claude-sonnet-5":   (3.00, 15.00),
    "claude-haiku-4.5":  (1.00,  5.00),
    "gpt-5":             (2.50, 10.00),
    # Gemini 3.x: Flash, Flash-Lite and Pro all price differently, so the bare
    # "gemini-3" fallback below (a blended guess) mispriced Flash. Longest-prefix
    # wins in price_for, so these specific ids override it. Verified against
    # provider pricing, Aug 2026 — keep current.
    "gemini-3-flash":        (0.50,  3.00),   # "Gemini 3 Flash" preview
    "gemini-3.5-flash":      (1.50,  9.00),
    "gemini-3.6-flash":      (1.50,  7.50),
    "gemini-3.7-flash":      (1.50,  7.50),
    "gemini-3.1-flash-lite": (0.25,  1.50),
    "gemini-3.5-flash-lite": (0.30,  2.50),
    "gemini-3.1-pro":        (2.00, 12.00),
    "gemini-3":          (1.25, 10.00),
    "deepseek":          (0.27,  1.10),
    "qwen":              (0.20,  0.60),
    # ---- prior generation ----
    "gpt-4o":            (2.50, 10.00),
    "gpt-4o-mini":       (0.15,  0.60),
    "o3-mini":           (1.10,  4.40),
    "claude-3-5-haiku":  (0.80,  4.00),
    "claude-3-5-sonnet": (3.00, 15.00),
    "claude-sonnet-4":   (3.00, 15.00),
    "claude-opus-4":     (15.00, 75.00),
    "gemini-1.5-flash":  (0.075, 0.30),
    "gemini-1.5-pro":    (1.25,  5.00),
    "gemini-2.0-flash":  (0.10,  0.40),
    "gemini-2.5-pro":    (1.25, 10.00),
}


def price_for(model: str) -> Optional[tuple]:
    """
    Longest matching prefix wins.

    The docstring above always said "longest-prefix match", but the loop
    returned the FIRST match in insertion order, and `gpt-4o` is declared
    before `gpt-4o-mini`. So gpt-4o-mini priced at $2.50/$10.00 instead of
    $0.15/$0.60 — a 16x overstatement on exactly the model people pick to keep
    costs down.
    """
    m = (model or "").split("/")[-1].lower()
    best_key, best_price = "", None
    for key, price in PRICES.items():
        if m.startswith(key) and len(key) > len(best_key):
            best_key, best_price = key, price
    return best_price


class _PhaseTimer:
    """
    Times a stage, records it on the budget, and streams it to the UI.

    `detail` is settable from inside the block — the phase usually learns what
    it did partway through ("→ chat, matched greeting pattern"), and that text
    is what makes the timeline row explain itself when clicked instead of
    being an opaque label with a duration.
    """

    def __init__(self, budget: "RunBudget", name: str):
        self.budget, self.name, self._t0 = budget, name, 0.0
        self.detail = ""

    def _emit(self, state: str, seconds: float = 0.0):
        try:
            from memory.ui_stream import stream_logger
            stream_logger.log_phase(self.name, state, seconds, self.detail)
        except Exception:
            pass                       # telemetry must never break the run

    def __enter__(self):
        self._t0 = time.monotonic()
        # Where the run currently IS. On a crash this is the last thing that
        # started, which is the one piece of context a failed memory record
        # cannot reconstruct afterwards: "[error during execution]" and
        # "[error during memory]" send you to different files.
        self.budget.last_phase = self.name
        self._emit("start")
        return self

    def __exit__(self, exc_type, exc, tb):
        elapsed = time.monotonic() - self._t0
        self.budget.add_seconds(self.name, elapsed)
        if exc is not None:
            # The phase that RAISED, remembered separately from `last_phase`.
            # Memory is written inside a "saving" phase, so by the time the
            # record is built `last_phase` says "saving" — which is true and
            # useless. This is the one that answers "where did it die?".
            self.budget.failed_phase = self.name
            if not self.detail:
                self.detail = f"failed: {exc}"
        self._emit("end", elapsed)
        try:
            from memory.runlog import runlog
            runlog.phase(self.name, elapsed, self.detail)
        except Exception:
            pass
        return False                   # never swallow the exception


class Cancelled(Exception):
    """Raised inside a run when the caller cancels it."""


class BudgetExceeded(Exception):
    """Raised when a ceiling is hit. Carries which one."""


@dataclass
class CancelToken:
    """Passed into a run so the UI can stop it. Cheap to check, safe to share."""
    _cancelled: bool = False
    reason: str = ""

    def cancel(self, reason: str = "cancelled by user"):
        self._cancelled = True
        self.reason = reason

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    def raise_if_cancelled(self):
        if self._cancelled:
            raise Cancelled(self.reason or "cancelled")


@dataclass
class PhaseUsage:
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    usd: float = 0.0
    seconds: float = 0.0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass
class RunBudget:
    """
    Ceilings for one task. Any of them may be None to disable that limit.

    max_steps is per phase; the others are for the whole run, because a task
    that spends its money in the research phase has still spent it.
    """
    max_steps: Optional[int] = 20
    max_tokens: Optional[int] = None
    max_usd: Optional[float] = None
    max_seconds: Optional[float] = None

    started: float = field(default_factory=time.monotonic)
    phases: Dict[str, PhaseUsage] = field(default_factory=dict)
    stop_reason: str = ""
    #: name of the most recently STARTED phase — see _PhaseTimer.__enter__
    last_phase: str = ""
    #: name of the phase that raised, if one did — see _PhaseTimer.__exit__
    failed_phase: str = ""
    unpriced_models: List[str] = field(default_factory=list)

    # ------------------------------------------------------------------ record
    def record(self, model: str, response: Any, phase: str = "run") -> PhaseUsage:
        """Pull the usage block off a LiteLLM response and price it."""
        usage = getattr(response, "usage", None) or {}
        get = (usage.get if isinstance(usage, dict)
               else lambda k, d=0: getattr(usage, k, d))
        prompt = int(get("prompt_tokens", 0) or 0)
        completion = int(get("completion_tokens", 0) or 0)

        cached = 0
        details = get("prompt_tokens_details", None)
        if details is not None:
            cached = int((details.get("cached_tokens", 0)
                          if isinstance(details, dict)
                          else getattr(details, "cached_tokens", 0)) or 0)
        cached = cached or int(get("cache_read_input_tokens", 0) or 0)

        return self.record_usage(model, prompt, completion, cached, phase)

    def record_usage(self, model: str, prompt: int, completion: int,
                     cached: int = 0, phase: str = "run") -> PhaseUsage:
        """
        Record raw counts, for call sites that do not hand back a LiteLLM
        response object.

        Instructor returns a Pydantic model, so the trade-off matrix call was
        invisible to accounting; so were the memory router and the summariser.
        A total that quietly omits three call sites is worse than no total,
        because it looks authoritative.
        """
        pu = self.phases.setdefault(phase, PhaseUsage())
        pu.calls += 1
        prompt, completion, cached = int(prompt or 0), int(completion or 0), int(cached or 0)
        pu.prompt_tokens += prompt
        pu.completion_tokens += completion
        pu.cached_tokens += cached

        # Flight recorder: every call that touches a provider leaves a row in
        # runs.jsonl. This is the single choke point all call sites share, so
        # instrumenting here means new call sites are recorded for free.
        try:
            from memory.runlog import runlog
            runlog.llm_call(model, phase, prompt, completion, cached)
        except Exception:
            pass

        price = price_for(model)
        if price:
            # cached input is billed at roughly a tenth on every provider that
            # offers it; treating it as full price overstates cost badly on the
            # long-context runs this project is built around
            uncached = max(0, prompt - cached)
            pu.usd += (uncached * price[0] + cached * price[0] * 0.1
                       + completion * price[1]) / 1_000_000
        elif model not in self.unpriced_models:
            self.unpriced_models.append(model)
            if self.max_usd:
                logger.warning(
                    f"Cost ceiling ${self.max_usd:.2f} is set, but '{model}' has "
                    f"no entry in budget.PRICES, so its spend counts as $0 and the "
                    f"ceiling CANNOT stop this run. Add its price to enforce the cap.")
        return pu

    # ------------------------------------------------------------------ totals
    @property
    def total_tokens(self) -> int:
        return sum(p.total_tokens for p in self.phases.values())

    @property
    def total_prompt_tokens(self) -> int:
        """Input tokens across every phase, cached ones included."""
        return sum(p.prompt_tokens for p in self.phases.values())

    @property
    def total_completion_tokens(self) -> int:
        """Output tokens across every phase."""
        return sum(p.completion_tokens for p in self.phases.values())

    @property
    def total_usd(self) -> float:
        return sum(p.usd for p in self.phases.values())

    @property
    def total_calls(self) -> int:
        return sum(p.calls for p in self.phases.values())

    @property
    def cached_tokens(self) -> int:
        return sum(p.cached_tokens for p in self.phases.values())

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self.started

    # ------------------------------------------------------------------ limits
    def exceeded(self) -> Optional[str]:
        if self.max_tokens and self.total_tokens >= self.max_tokens:
            return f"token ceiling reached ({self.total_tokens:,} >= {self.max_tokens:,})"
        if self.max_usd and self.total_usd >= self.max_usd:
            return f"cost ceiling reached (${self.total_usd:.2f} >= ${self.max_usd:.2f})"
        if self.max_seconds and self.elapsed >= self.max_seconds:
            return f"time limit reached ({self.elapsed:.0f}s >= {self.max_seconds:.0f}s)"
        return None

    # ------------------------------------------------------------------ timing
    def phase(self, name: str):
        """
        Context manager timing one stage and announcing it to the UI.

        Tokens alone do not explain a slow turn: a phase can be cheap and slow
        (waiting on a provider) or expensive and fast. Recording wall time per
        phase is what turns "it took 107 seconds" into "the trade-off matrix
        took 84 of them".
        """
        return _PhaseTimer(self, name)

    def add_seconds(self, phase: str, seconds: float) -> None:
        self.phases.setdefault(phase, PhaseUsage()).seconds += max(0.0, seconds)

    def check(self, cancel: Optional[CancelToken] = None):
        """Call once per loop iteration. Raises rather than returning a flag."""
        if cancel is not None and cancel.cancelled:
            self.stop_reason = cancel.reason or "cancelled"
            raise Cancelled(self.stop_reason)
        why = self.exceeded()
        if why:
            self.stop_reason = why
            raise BudgetExceeded(why)

    # ------------------------------------------------------------------ report
    def summary(self) -> str:
        lines = [f"tokens {self.total_tokens:,} "
                 f"(cached {self.cached_tokens:,})  "
                 f"calls {self.total_calls}  "
                 f"{self.elapsed:.1f}s" +
                 (f"  ${self.total_usd:.4f}" if self.total_usd else "")]
        for name, p in self.phases.items():
            lines.append(f"   {name:<12} {p.calls:>3} calls  "
                         f"in {p.prompt_tokens:>8,}  out {p.completion_tokens:>7,}  "
                         f"cached {p.cached_tokens:>8,}" +
                         (f"  ${p.usd:.4f}" if p.usd else ""))
        if self.unpriced_models:
            lines.append(f"   (no price table for: {', '.join(self.unpriced_models)} "
                         f"- token counts are exact, cost is not)")
        if self.stop_reason:
            lines.append(f"   stopped: {self.stop_reason}")
        return "\n".join(lines)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "input_tokens": self.total_prompt_tokens,
            "output_tokens": self.total_completion_tokens,
            "tokens": self.total_tokens,
            "cached_tokens": self.cached_tokens,
            "calls": self.total_calls,
            "usd": round(self.total_usd, 6),
            "seconds": round(self.elapsed, 2),
            "stop_reason": self.stop_reason,
            "unpriced_models": list(self.unpriced_models),
            "phases": {k: {"calls": v.calls, "prompt": v.prompt_tokens,
                           "completion": v.completion_tokens,
                           "cached": v.cached_tokens, "usd": round(v.usd, 6),
                           "seconds": round(v.seconds, 2)}
                       for k, v in self.phases.items()},
        }

    # ---------------------------------------------------------------- display
    def report(self) -> str:
        """
        End-of-task usage block, for the user rather than the log.

        Input and output are shown separately because they are priced
        differently — often 4-5x apart — so a single "tokens" figure tells you
        almost nothing about what a run cost. Cached input is called out for
        the same reason: it bills at roughly a tenth, and on this project's
        long-context runs it is usually the majority of the input.
        """
        if not self.total_calls:
            return ""

        cached = self.cached_tokens
        fresh_in = max(0, self.total_prompt_tokens - cached)

        lines = ["", "─" * 52, "Token usage"]
        lines.append(f"  input      {self.total_prompt_tokens:>12,}"
                     + (f"   ({fresh_in:,} fresh + {cached:,} cached)" if cached else ""))
        lines.append(f"  output     {self.total_completion_tokens:>12,}")
        lines.append(f"  TOTAL      {self.total_tokens:>12,}")
        lines.append("")

        # Per-phase wall time is the answer to "why did that take so long".
        # It is deliberately printed next to the tokens, because the slow phase
        # and the expensive phase are often not the same one.
        for name, p in self.phases.items():
            share = (f"{100.0 * p.seconds / self.elapsed:.0f}%"
                     if self.elapsed > 0 and p.seconds else "")
            lines.append(f"  {name:<11}{p.seconds:>7.1f}s {share:>5}   "
                         f"in {p.prompt_tokens:>8,}   out {p.completion_tokens:>7,}   "
                         f"{p.calls} call{'s' if p.calls != 1 else ''}")

        accounted = sum(p.seconds for p in self.phases.values())
        overhead = self.elapsed - accounted
        if overhead > 0.5:
            # indexing, embedding, file IO, SQLite - everything between phases
            lines.append(f"  {'other':<11}{overhead:>7.1f}s "
                         f"{100.0 * overhead / self.elapsed:>4.0f}%   "
                         f"(indexing, embeddings, disk)")
        lines.append("")

        cost = (f"${self.total_usd:.4f}" if self.total_usd
                else ("not priced" if self.unpriced_models else "$0.0000"))
        lines.append(f"  {self.total_calls} API call"
                     f"{'s' if self.total_calls != 1 else ''}   "
                     f"{self.elapsed:.1f}s   {cost}")

        if self.unpriced_models:
            lines.append(f"  (no price for {', '.join(self.unpriced_models)} — "
                         f"token counts are exact, cost is not)")
        if self.stop_reason:
            lines.append(f"  stopped: {self.stop_reason}")
        lines.append("─" * 52)
        return "\n".join(lines)
