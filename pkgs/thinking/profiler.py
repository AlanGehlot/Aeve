"""
Per-run wall-clock profiler — "where did the time go?"

Response time is the live pain: a run can sit for minutes and it is not obvious
whether the wall clock went to model generation, to the free-tier rate-limit
throttle waiting between calls, to terminal commands, or to memory search. This
records the elapsed time of every such event and, at the end of each run,
writes a readable Markdown report to `logs/perf-<timestamp>.md` next to the app.

It is deliberately hooked at the few CHOKE POINTS every unit of work flows
through, not sprinkled across the codebase:

    model calls     -> thinking/llm.py     (both the streaming and blocking paths)
    throttle waits   -> thinking/ratelimit.py (time spent asleep under the RPM cap)
    tool execution   -> thinking/executor.py (one dispatcher, every tool)
    run lifecycle    -> core.py             (start_run / end_run bracket a request)

Design rules:
  * NEVER let profiling break a run. Every public entry is wrapped so a bug
    here can only cost a log line, never the task.
  * Zero cost when disabled or when no run is active (`record` is a fast return).
  * Append each event to the file as it happens, so a run that HANGS still
    leaves a partial report showing what it was doing when it stuck.
  * One report per run. Concurrent runs (rare on a single-user desktop) share
    the current run and interleave; that is acceptable for a diagnostic.
"""
from __future__ import annotations

import os
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from typing import Any, Dict, List, Optional

try:                                     # a diagnostic must never fail to import
    from memory.logger import get_logger
    logger = get_logger(__name__)
except Exception:                        # fall back to stdlib if memory pkg is unavailable
    import logging
    logger = logging.getLogger(__name__)

# ---- module state ----------------------------------------------------------
_enabled: bool = True
_log_dir: str = ""
_lock = threading.Lock()

# the currently-open run, or None
_run: Optional["_Run"] = None


class _Run:
    __slots__ = ("label", "t0", "wall0", "events", "path", "fh", "meta")

    def __init__(self, label: str, path: str, meta: Dict[str, Any]):
        self.label = label
        self.t0 = time.perf_counter()          # monotonic, for durations
        self.wall0 = time.time()               # for the human timestamp
        self.events: List[Dict[str, Any]] = []
        self.path = path
        self.meta = meta or {}
        self.fh = None                         # opened lazily on first write


def configure(enabled: bool = True, log_dir: str = "") -> None:
    """Set from config at startup. `log_dir` is created on demand."""
    global _enabled, _log_dir
    _enabled = bool(enabled)
    if log_dir:
        _log_dir = log_dir
    logger.info(f"perf profiler: {'on' if _enabled else 'off'}"
                + (f", logs -> {_log_dir}" if _log_dir else ""))


def is_enabled() -> bool:
    return _enabled and bool(_run)


def now() -> float:
    """perf_counter passthrough, for call sites that time a span by hand."""
    return time.perf_counter()


def _safe_slug(text: str, n: int = 40) -> str:
    keep = "".join(c if c.isalnum() or c in "-_ " else "" for c in (text or ""))
    return ("-".join(keep.split()) or "run")[:n]


def start_run(label: str, meta: Optional[Dict[str, Any]] = None) -> None:
    """Open a fresh report for one user request. Cheap and never raises."""
    global _run
    if not _enabled:
        return
    try:
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
        fname = f"perf-{stamp}-{_safe_slug(label)}.md"
        directory = _log_dir or os.path.join(os.getcwd(), "logs")
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, fname)
        with _lock:
            _run = _Run(label, path, meta or {})
            _write_header(_run)
    except Exception as e:                       # profiling must never break a run
        _run = None
        logger.warning(f"perf start_run failed: {e}")


def record(category: str, name: str, seconds: float, **meta: Any) -> None:
    """Log one finished event. No-op if profiling is off or no run is open."""
    r = _run
    if not _enabled or r is None:
        return
    try:
        seconds = float(seconds)
        if seconds < 0:
            seconds = 0.0
        rel_end = time.perf_counter() - r.t0
        ev = {"cat": category, "name": name, "dur": seconds,
              "start": max(0.0, rel_end - seconds), "meta": meta}
        with _lock:
            r.events.append(ev)
            _append_line(r, ev)
    except Exception:
        pass


@contextmanager
def span(category: str, name: str, **meta: Any):
    """Time a synchronous block: `with span('phase', 'triage'): ...`."""
    t = time.perf_counter()
    try:
        yield
    finally:
        record(category, name, time.perf_counter() - t, **meta)


@asynccontextmanager
async def aspan(category: str, name: str, **meta: Any):
    """Time an async block: `async with aspan('model_call', model): ...`."""
    t = time.perf_counter()
    try:
        yield
    finally:
        record(category, name, time.perf_counter() - t, **meta)


def end_run(outcome: str = "") -> Optional[str]:
    """Flush the summary and close the run. Returns the report path."""
    global _run
    r = _run
    if r is None:
        return None
    try:
        with _lock:
            _write_summary(r, outcome)
            if r.fh is not None:
                try:
                    r.fh.close()
                except Exception:
                    pass
            path = r.path
            _run = None
        return path
    except Exception as e:
        _run = None
        logger.warning(f"perf end_run failed: {e}")
        return None


# ---- report writing --------------------------------------------------------
def _fh(r: "_Run"):
    if r.fh is None:
        r.fh = open(r.path, "a", encoding="utf-8")
    return r.fh


def _write_header(r: "_Run") -> None:
    started = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r.wall0))
    extra = "".join(f" · {k}={v}" for k, v in r.meta.items() if v)
    fh = _fh(r)
    fh.write(f"# Aeve run — {r.label}\n\n")
    fh.write(f"started {started}{extra}\n\n")
    fh.write("## Live timeline\n\n")
    fh.write("```\n")
    fh.write(f"{'t+':>8}  {'took':>9}  event\n")
    fh.flush()


def _fmt_secs(s: float) -> str:
    if s >= 60:
        return f"{int(s // 60)}m{s % 60:04.1f}s"
    return f"{s:6.2f}s"


def _tokens_note(meta: Dict[str, Any]) -> str:
    ti, to = meta.get("tokens_in"), meta.get("tokens_out")
    if ti is None and to is None:
        return ""
    def k(v):
        try:
            v = int(v)
        except (TypeError, ValueError):
            return "?"
        return f"{v/1000:.1f}k" if v >= 1000 else str(v)
    return f"  in={k(ti)} out={k(to)}"


def _append_line(r: "_Run", ev: Dict[str, Any]) -> None:
    try:
        label = ev["name"]
        if ev["cat"] == "tool":
            label = f"tool:{label}"
        elif ev["cat"] != "model_call":
            label = f"{ev['cat']}:{label}"
        ph = ev["meta"].get("phase")
        note = _tokens_note(ev["meta"])
        extra = (f"  [{ph}]" if ph else "") + note
        fh = _fh(r)
        fh.write(f"{ev['start']:8.1f}  {_fmt_secs(ev['dur']):>9}  {label}{extra}\n")
        fh.flush()
    except Exception:
        pass


def _write_summary(r: "_Run", outcome: str) -> None:
    wall = time.perf_counter() - r.t0
    fh = _fh(r)
    fh.write("```\n\n")

    # aggregate by bucket: tools split per tool name, everything else by category
    buckets: Dict[str, Dict[str, float]] = {}
    tok_in = tok_out = 0
    for ev in r.events:
        if ev["cat"] == "tool":
            key = f"tool:{ev['name']}"
        else:
            key = ev["cat"]
        b = buckets.setdefault(key, {"total": 0.0, "count": 0, "max": 0.0})
        b["total"] += ev["dur"]
        b["count"] += 1
        b["max"] = max(b["max"], ev["dur"])
        if ev["cat"] == "model_call":
            tok_in += int(ev["meta"].get("tokens_in") or 0)
            tok_out += int(ev["meta"].get("tokens_out") or 0)

    # wall can never be shorter than the longest single event; floor it so a
    # clock hiccup can't yield nonsense percentages. A category total may still
    # exceed wall when work ran in PARALLEL — that over-100% is real signal.
    if buckets:
        wall = max(wall, max(b["max"] for b in buckets.values()))

    fh.write("## Where the time went\n\n")
    fh.write("| category | total | % wall | count | avg | slowest |\n")
    fh.write("|---|---:|---:|---:|---:|---:|\n")
    for key, b in sorted(buckets.items(), key=lambda kv: kv[1]["total"], reverse=True):
        pct = (100.0 * b["total"] / wall) if wall > 0 else 0.0
        avg = b["total"] / b["count"] if b["count"] else 0.0
        fh.write(f"| {key} | {_fmt_secs(b['total']).strip()} | {pct:4.0f}% "
                 f"| {b['count']} | {_fmt_secs(avg).strip()} | {_fmt_secs(b['max']).strip()} |\n")
    fh.write(f"| **wall clock** | **{_fmt_secs(wall).strip()}** | 100% | | | |\n\n")

    # headline
    mc = buckets.get("model_call", {})
    tw = buckets.get("throttle_wait", {})
    parts = [f"wall {_fmt_secs(wall).strip()}"]
    if mc:
        parts.append(f"{mc['count']} model calls ({_fmt_secs(mc['total']).strip()})")
    if tok_in or tok_out:
        parts.append(f"tokens {tok_in/1000:.0f}k in / {tok_out/1000:.0f}k out")
    if tw:
        parts.append(f"throttle wait {_fmt_secs(tw['total']).strip()}")
    if outcome:
        parts.append(f"outcome: {outcome}")
    fh.write("**" + " · ".join(parts) + "**\n\n")

    # a hint the user can act on
    if wall > 0 and buckets:
        top = max(buckets.items(), key=lambda kv: kv[1]["total"])
        share = min(100.0, 100.0 * top[1]["total"] / wall)
        if share >= 40:
            fh.write(f"> Biggest sink: **{top[0]}** at {share:.0f}% of wall time")
            if top[0] == "throttle_wait":
                fh.write(" — this is the RPM cap pacing your calls; raise or "
                         "remove the throttle by the send button, or move off the "
                         "free tier, to cut it.")
            elif top[0] == "model_call":
                fh.write(" — generation itself dominates; a faster model or "
                         "shorter context is the lever.")
            fh.write("\n\n")

    # slowest individual events
    slowest = sorted(r.events, key=lambda e: e["dur"], reverse=True)[:8]
    if slowest:
        fh.write("## Slowest single events\n\n")
        fh.write("```\n")
        for ev in slowest:
            label = ev["name"] if ev["cat"] == "model_call" else f"{ev['cat']}:{ev['name']}"
            fh.write(f"{_fmt_secs(ev['dur']):>9}  at t+{ev['start']:.0f}s  {label}"
                     f"{_tokens_note(ev['meta'])}\n")
        fh.write("```\n")
    fh.flush()
