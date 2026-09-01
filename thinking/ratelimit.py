"""
Client-side requests-per-minute throttle for model calls.

Free provider tiers cap requests per minute (Google's direct free tier is ~10
RPM for Flash). Aeve's ReAct loops fire calls as fast as they can, so a run
blows past that cap and dies on a 429. This paces EVERY model call so at most
`rpm` of them start per minute — trading latency for staying under the cap,
which the user chooses with the control by the send button.

It works by wrapping `litellm.acompletion` once, so it covers every call site
(both ReAct loops, triage, trade-off via Instructor, memory selection,
summaries) without threading a limiter through each of them. rpm=0 disables it
and restores full speed.
"""
from __future__ import annotations

import asyncio
import time
from typing import Optional

from memory.logger import get_logger

logger = get_logger(__name__)

_rpm: int = 0                 # 0 = throttle off
_next_allowed: float = 0.0    # monotonic time the next call may start
_lock: Optional[asyncio.Lock] = None
_installed: bool = False


def _get_lock() -> asyncio.Lock:
    # Created lazily inside a running loop so import order never matters.
    global _lock
    if _lock is None:
        _lock = asyncio.Lock()
    return _lock


def get_rpm() -> int:
    return _rpm


def set_rpm(rpm) -> int:
    """Set the per-minute cap (0 = off) and make sure the throttle is installed."""
    global _rpm
    try:
        _rpm = max(0, min(600, int(rpm or 0)))
    except (TypeError, ValueError):
        _rpm = 0
    _install()
    logger.info(f"model-call throttle: {_rpm or 'off'} req/min")
    return _rpm


async def acquire() -> None:
    """Block until another model call is allowed to start."""
    global _next_allowed
    if _rpm <= 0:
        return
    interval = 60.0 / _rpm
    async with _get_lock():
        now = time.monotonic()
        wait = _next_allowed - now
        if wait > 0:
            await asyncio.sleep(wait)
            now = time.monotonic()
            try:                                   # surface the throttle's cost in the perf report
                from thinking import profiler as _prof
                _prof.record("throttle_wait", "rpm", wait)
            except Exception:
                pass
        # schedule the next slot one interval after this call starts
        _next_allowed = max(now, _next_allowed) + interval


def _install() -> None:
    """Wrap litellm.acompletion once so every model call is paced."""
    global _installed
    if _installed:
        return
    try:
        import litellm
        orig = litellm.acompletion
        if getattr(orig, "_aeve_throttled", False):
            _installed = True
            return

        async def _throttled(*args, **kwargs):
            await acquire()
            return await orig(*args, **kwargs)

        _throttled._aeve_throttled = True      # idempotence marker
        _throttled._aeve_orig = orig           # so it can be unwrapped/inspected
        litellm.acompletion = _throttled
        _installed = True
    except Exception as e:                     # never let telemetry break a run
        logger.warning(f"could not install model-call throttle: {e}")
