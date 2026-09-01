"""
Resilient LLM completion.

Every internal call — triage, the chat reply, memory selection, summaries,
directive extraction — went through `router_model`, which defaults to a
free-tier Gemini capped at 20 requests/day. When that quota ran out a plain
"hi" died with `could not generate a reply`, and switching the *thinking* model
to OpenRouter or Claude did not help because these calls never used it.

`acompletion()` here tries the requested model, then FALLS BACK across the other
configured models (router → thinking → flagship → editor, de-duplicated) on a
rate-limit or transient provider error, so one exhausted provider cannot brick
the turn. A model that returns 429 is put on a short cooldown (honouring the
provider's retry-after, capped) so it is skipped rather than retried-first on
the next call — the app stays responsive on the working provider.

Non-transient errors (bad request, auth) are raised unchanged: masking those
would only hide a real misconfiguration.

Tests replace `litellm.acompletion`; this wrapper calls it by attribute each
time, so a stubbed module is still honoured.
"""
from __future__ import annotations

import asyncio
import random
import re
import threading
import time
from typing import Any, List, Optional

from memory.logger import get_logger

logger = get_logger(__name__)

_COOLDOWN: dict = {}
_LOCK = threading.Lock()
_INFERENCE_SEMA: Optional[asyncio.Semaphore] = None
_MAX_COOLDOWN = 120.0          # cap a parsed retry-after; never skip for minutes
_DEFAULT_COOLDOWN = 30.0
#: When EVERY model in the chain is rate-limited at once, wait for the soonest one
#: to come off cooldown and retry, up to this many seconds total. A per-minute
#: limit is waited out (a slow success beats a hard failure); a daily-quota wall,
#: whose retry-after exceeds this budget, still fails fast instead of stalling.
_RATE_WAIT_BUDGET = 90.0

_SEMA_LOOP = None

def _get_inference_lock() -> asyncio.Semaphore:
    global _INFERENCE_SEMA, _SEMA_LOOP
    try:
        current_loop = asyncio.get_running_loop()
    except RuntimeError:
        current_loop = None

    if _INFERENCE_SEMA is None or _SEMA_LOOP is not current_loop:
        try:
            import psutil
            # Basic heuristic: 1 concurrent model run per 8GB of free memory, min 1, max 4
            free_gb = psutil.virtual_memory().available / (1024 ** 3)
            concurrency = max(1, min(4, int(free_gb / 8)))
        except ImportError:
            concurrency = 1
        logger.info(f"Setting local LLM inference concurrency to {concurrency}")
        _INFERENCE_SEMA = asyncio.Semaphore(concurrency)
        _SEMA_LOOP = current_loop
    return _INFERENCE_SEMA


_API_SEMA: Optional[asyncio.Semaphore] = None
_API_LOOP = None


def _get_api_lock() -> asyncio.Semaphore:
    """Parallelism cap for HOSTED API calls -- capping CONCURRENT in-flight
    requests, which is what providers actually limit (as requests finish, new
    ones take their place). The old default of 4 throttled a multi-agent fan-out
    to a crawl for no reason; the real ceiling is the provider's concurrent limit
    (e.g. DeepInfra allows ~200), so the default here is generous and the value
    is CONFIGURABLE per provider -- never hardcode one vendor's number.

    Precedence: AEVE_API_CONCURRENCY env > config.api_concurrency > default (24).
    Set it to your provider's concurrent limit for full throughput; lower it for
    a stricter tier. Cooldown/retry still covers the occasional 429."""
    global _API_SEMA, _API_LOOP
    try:
        current_loop = asyncio.get_running_loop()
    except RuntimeError:
        current_loop = None
    if _API_SEMA is None or _API_LOOP is not current_loop:
        import os
        cap = None
        env = os.environ.get("AEVE_API_CONCURRENCY")
        if env:
            try:
                cap = int(env)
            except Exception:
                cap = None
        if cap is None:
            try:
                from config import DEFAULT_CONFIG
                cap = int(getattr(DEFAULT_CONFIG, "api_concurrency", 0) or 0)
            except Exception:
                cap = 0
        if not cap or cap < 1:
            cap = 24                       # provider-agnostic sane default
        _API_SEMA = asyncio.Semaphore(cap)
        _API_LOOP = current_loop
        logger.info(f"API concurrency cap: {cap} in-flight request(s).")
    return _API_SEMA


def _acquire(kw: dict):
    """Pick the right throttle: LOCAL generation (a configured `api_base` --
    Ollama/LM Studio/llama.cpp/vLLM) is RAM-capped (1-4, OOM protection); a
    HOSTED API model gets the modest parallel cap above."""
    if kw.get("api_base"):
        return _get_inference_lock()
    return _get_api_lock()

def _now() -> float:
    return time.time()


def _prof_model(model: str, t0: float, resp: Any, phase: str) -> None:
    """Record one model call's wall time (+token usage) with the profiler.

    Timed here rather than by wrapping litellm.acompletion because the STREAMING
    path only finishes when the whole stream is consumed inside `_stream_once`;
    timing the awaited result is what captures true generation time. Never raises.
    """
    try:
        from thinking import profiler as _prof
        ti = to = None
        usage = getattr(resp, "usage", None)
        if usage is not None:
            ti = getattr(usage, "prompt_tokens", None)
            to = getattr(usage, "completion_tokens", None)
        _prof.record("model_call", model, time.perf_counter() - t0,
                     phase=phase, tokens_in=ti, tokens_out=to)
    except Exception:
        pass


def _is_rate_limit(exc: Exception) -> bool:
    name = type(exc).__name__
    if "RateLimit" in name or "ResourceExhausted" in name:
        return True
    s = str(exc)
    return "429" in s or "RESOURCE_EXHAUSTED" in s or "quota" in s.lower()


def _is_transient(exc: Exception) -> bool:
    name = type(exc).__name__
    s = str(exc).lower()
    if any(t in name for t in ("APIConnectionError", "Timeout", "InternalServerError",
                               "ServiceUnavailable", "APIError", "Overloaded")):
        return True
    return any(t in s for t in ("timeout", "temporarily", "overloaded",
                                "connection error", "503", "502", "500"))


def _retry_after(exc: Exception) -> float:
    """Seconds the provider asked us to wait, parsed from the error, capped."""
    s = str(exc)
    m = (re.search(r"retry(?:_?delay|\s+in)[\"'\s:]*([0-9]+(?:\.[0-9]+)?)\s*s", s, re.I)
         or re.search(r'"retryDelay"\s*:\s*"?([0-9]+(?:\.[0-9]+)?)', s))
    if m:
        try:
            return min(float(m.group(1)), _MAX_COOLDOWN)
        except ValueError:
            pass
    return _DEFAULT_COOLDOWN


def _cooldown(model: str, secs: float) -> None:
    with _LOCK:
        _COOLDOWN[model] = _now() + secs


def _cooling(model: str) -> bool:
    with _LOCK:
        return _COOLDOWN.get(model, 0.0) > _now()


def _soonest_cooldown(models: List[str]) -> float:
    """Seconds until the first of `models` comes off cooldown. _DEFAULT_COOLDOWN if
    none are currently cooling (shouldn't happen on the wait path, but safe)."""
    with _LOCK:
        now = _now()
        waits = [_COOLDOWN[m] - now for m in models
                 if _COOLDOWN.get(m, 0.0) > now]
    return min(waits) if waits else _DEFAULT_COOLDOWN


async def _cancellable_sleep(secs: float, cancel: Any = None) -> None:
    """Sleep `secs`, but in small slices so a Stop is honoured within ~0.5s instead
    of after the whole wait."""
    end = time.monotonic() + max(0.0, secs)
    while True:
        _raise_if_cancelled(cancel)
        remaining = end - time.monotonic()
        if remaining <= 0:
            return
        await asyncio.sleep(min(0.5, remaining))


def _backoff(attempt: int, retry_after: float = 0.0) -> float:
    """Exponential backoff with JITTER for a rate-limited retry.

    Two independent things go wrong without this:
      * fixed waits stack — a model that keeps refusing should be given
        progressively more room (2s, 4s, 8s…), not hammered on a constant timer;
      * a herd of concurrent agents that all 429 on the SAME model parse the SAME
        retry-after and, without jitter, wake in the same millisecond and re-burst
        the API — re-tripping the limit they were waiting out.

    So: grow exponentially (2^(attempt+1), capped), never wait less than the
    provider's own retry-after, then apply EQUAL JITTER — wait at least half the
    interval (honouring the provider) and randomise the rest, so stalled agents
    fan out across the window instead of colliding. Never hardcode a vendor's
    number; the provider's retry-after is the floor and the cap is generic."""
    exp = min(_MAX_COOLDOWN, 2.0 ** (min(attempt, 8) + 1))   # 2,4,8,… capped
    base = max(exp, max(0.0, retry_after))
    return base * 0.5 + random.uniform(0.0, base * 0.5)


def fallback_chain(primary: Optional[str], config: Any) -> List[str]:
    """[primary, then the other configured models], de-duplicated, empties dropped."""
    chain: List[str] = []
    if config is None:
        try:
            from config import DEFAULT_CONFIG as config          # live-ish default
        except Exception:
            config = None
    for m in ([primary] +
              [getattr(config, a, None) for a in
               ("router_model", "thinking_model", "flagship_model", "editor_model")]):
        if m and m not in chain:
            chain.append(m)
    return chain or ([primary] if primary else [])


def ordered_models(primary: Optional[str], config: Any = None,
                   fallbacks: Optional[List[str]] = None) -> List[str]:
    """
    The models to try for a call, cooling-down-aware. Exposed so callers that
    cannot use `acompletion()` directly (e.g. the Instructor structured-output
    path in tradeoff.py) can still fall back across providers.
    """
    chain = fallbacks if fallbacks is not None else fallback_chain(primary, config)
    ready = [m for m in chain if not _cooling(m)]
    return (ready + [m for m in chain if m not in ready]) if ready else list(chain)


def classify_failure(model: str, exc: Exception) -> str:
    """'rate_limit' | 'transient' | 'fatal'. Sets the model's cooldown on 429."""
    if _is_rate_limit(exc):
        _cooldown(model, _retry_after(exc))
        return "rate_limit"
    if _is_transient(exc):
        return "transient"
    return "fatal"


def _rec_llm_error(phase: str, model: str, kind: str, exc: Exception,
                   attempt: int = 0) -> None:
    """Record an API failure to the flight recorder (~/.aeve/logs/runs.jsonl) so a
    rate-limit / timeout that a fan-out agent silently swallowed is still on disk,
    attributable to its phase and model. Never raises -- a diagnostic must not be
    able to crash the thing it observes."""
    try:
        from memory.runlog import runlog
        runlog.llm_error(phase, f"[{kind}] {model}: {type(exc).__name__}: {exc}",
                         attempt=attempt)
    except Exception:
        pass


def _with_local_endpoint(kw: dict, config: Any) -> dict:
    """Route generation at a LOCAL OpenAI-compatible server when one is configured
    (ModelConfig.api_base — Ollama, LM Studio, llama.cpp, vLLM). litellm reads
    api_base straight from the call kwargs, so this one injection is the whole
    wire: set it once and every model call — both loops, streaming and not — goes
    there. A placeholder api_key is supplied because the openai/* providers demand
    one while a local server ignores it; an explicit key already in kw wins.

    Note: this is GLOBAL. When api_base is set, point every model field
    (router/thinking/flagship/editor) at a local model too — otherwise a hosted
    model in the chain would be sent to your local endpoint.
    """
    base = getattr(config, "api_base", "") if config is not None else ""
    if base:
        kw.setdefault("api_base", base)
        kw.setdefault("api_key", "sk-local")
    return kw


async def acompletion(model: str, messages: list, *, config: Any = None,
                      fallbacks: Optional[List[str]] = None,
                      budget: Any = None, phase: str = "run", **kw):
    """
    litellm.acompletion with automatic cross-model fallback.

    `budget`, when given, is recorded against the model that actually served the
    request (so accounting follows a fallback). Callers that record usage
    themselves should NOT also pass budget here.
    """
    import litellm
    litellm.drop_params = True
    kw = _with_local_endpoint(kw, config)

    chain = fallbacks if fallbacks is not None else fallback_chain(model, config)

    last_exc: Optional[Exception] = None
    waited_total = 0.0
    attempt = 0
    # Outer loop = the RETRY-WITH-BACKOFF layer. The inner loop tries each model
    # in the chain once (cooling-down-aware). If EVERY model is rate-limited this
    # pass, we don't give up — a 429 is usually a transient concurrency/per-minute
    # limit, and with a single-model provider (e.g. DeepInfra) there is nothing to
    # "fall back" to, so raising here silently drops the agent's whole result
    # (the old "0 survived verification" bug). Instead we back off with jitter and
    # retry the SAME chain, bounded by _RATE_WAIT_BUDGET.
    while True:
        # try models not on cooldown first, but never drop one entirely
        ready = [m for m in chain if not _cooling(m)]
        order = ready + [m for m in chain if m not in ready] if ready else chain
        for i, m in enumerate(order):
            try:
                _t0 = time.perf_counter()
                async with _acquire(kw):
                    resp = await litellm.acompletion(model=m, messages=messages, **kw)

                if resp is None or getattr(resp, "choices", None) is None:
                    raise RuntimeError("LLM API returned an empty or malformed response (None or missing choices)")

                _prof_model(m, _t0, resp, phase)
                if budget is not None:
                    try:
                        budget.record(m, resp, phase=phase)
                    except Exception:
                        pass
                if m != model:
                    logger.info(f"LLM fallback: '{model}' unavailable, served by '{m}'.")
                return resp
            except Exception as e:                   # noqa: BLE001 — classified below
                last_exc = e
                if _is_rate_limit(e):
                    _cooldown(m, _retry_after(e))
                    _rec_llm_error(phase, m, "rate_limit", e, attempt)
                    logger.warning(f"Model '{m}' rate-limited; cooling ~"
                                   f"{_retry_after(e):.0f}s and falling back.")
                    continue
                if _is_transient(e) and i < len(order) - 1:
                    _rec_llm_error(phase, m, "transient", e, attempt)
                    logger.warning(f"Model '{m}' transient error "
                                   f"({type(e).__name__}); falling back.")
                    continue
                _rec_llm_error(phase, m, "fatal", e, attempt)
                raise                                # real misconfig: surface it
        # Fell through ⇒ every model in the chain is rate-limited right now. Back
        # off (exponential + jitter, floored at the provider's retry-after) and
        # retry, so N concurrent agents don't wake together and re-burst the API.
        soon = _soonest_cooldown(chain)
        wait = _backoff(attempt, retry_after=soon)
        if waited_total + wait > _RATE_WAIT_BUDGET:
            if last_exc is not None:
                _rec_llm_error(phase, model, "rate_limit_exhausted",
                               last_exc, attempt)
            break                                    # daily-quota wall: fail fast
        logger.warning(f"All models rate-limited; backing off {wait:.1f}s "
                       f"(jittered, attempt {attempt + 1}) then retrying "
                       f"({waited_total + wait:.0f}s of {_RATE_WAIT_BUDGET:.0f}s budget).")
        await asyncio.sleep(wait)
        waited_total += wait
        attempt += 1
    # exhausted the wait budget with every model still limited
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("no model available for completion")


# --------------------------------------------------------------------------
# Streaming variant
# --------------------------------------------------------------------------
# `acompletion()` above cannot be cancelled: `await litellm.acompletion(...)`
# is one awaitable that either returns a whole reply or nothing, so a Stop
# pressed at second 2 of a 40-second generation is only noticed at second 40.
# `acomplete()` consumes the reply as chunks and checks the cancel token
# between them, so a Stop lands mid-generation.
#
# It deliberately keeps the SAME return shape as the blocking call — a
# ModelResponse with `.choices[0].message` carrying `content` and `tool_calls`
# — because the ReAct loop feeds that message straight back into `messages`.
# Reassembly is `litellm.stream_chunk_builder`. Providers differ in how they
# chunk tool-call arguments, and a bad reassembly would corrupt the tool call
# rather than fail loudly, so any reassembly problem falls back to one
# non-streaming attempt on the same model before moving down the chain.
#
# `cancel` is swallowed here and never forwarded to litellm (it is not a
# provider parameter). `on_token` receives text deltas as they arrive; it is
# optional so this module stays independent of the UI layer.

class _StreamUnusable(Exception):
    """The provider streamed, but the chunks could not be reassembled."""


def _raise_if_cancelled(cancel: Any) -> None:
    if cancel is None:
        return
    try:
        cancelled = bool(cancel.cancelled)
    except Exception:
        return
    if cancelled:
        from thinking.budget import Cancelled
        raise Cancelled(getattr(cancel, "reason", None) or "cancelled by user")


def _chunk_text(chunk: Any) -> str:
    try:
        delta = chunk.choices[0].delta
    except Exception:
        return ""
    return getattr(delta, "content", None) or ""


async def _stream_once(model: str, messages: list, cancel: Any,
                       on_token: Any, kw: dict):
    """One streamed attempt against one model. -> ModelResponse."""
    import litellm
    litellm.drop_params = True

    builder = getattr(litellm, "stream_chunk_builder", None)
    if builder is None:                       # litellm too old to reassemble
        raise _StreamUnusable("litellm.stream_chunk_builder is unavailable")

    async def _open(with_usage: bool):
        extra = {"stream_options": {"include_usage": True}} if with_usage else {}
        # We only lock the OPENING of the stream to prevent massive spikes
        # when models are loading into VRAM. Once streaming starts, they are 
        # already generating. Alternatively, we can lock the entire generation.
        # Since local LLMs block completely on generation anyway, locking the whole
        # thing is the safest way to prevent OOM.
        return await litellm.acompletion(model=model, messages=messages,
                                         stream=True, **extra, **kw)

    try:
        async with _acquire(kw):
            stream = await _open(True)
    except Exception as e:
        # some providers reject stream_options; usage then comes back None and
        # budget.record falls back to its own estimate, which is acceptable
        if "stream_options" not in str(e):
            raise
        async with _acquire(kw):
            stream = await _open(False)

    chunks = []
    try:
        async with _acquire(kw):
            async for chunk in stream:
                chunks.append(chunk)
                if on_token is not None:
                    text = _chunk_text(chunk)
                    if text:
                        try:
                            on_token(text)
                        except Exception:
                            pass
                _raise_if_cancelled(cancel)
    finally:
        closer = getattr(stream, "aclose", None) or getattr(stream, "close", None)
        if closer is not None:
            try:
                res = closer()
                if hasattr(res, "__await__"):
                    await res
            except Exception:
                pass

    if not chunks:
        raise _StreamUnusable("provider returned an empty stream")
    try:
        built = builder(chunks, messages=messages)
    except Exception as e:
        raise _StreamUnusable(f"could not reassemble stream: {e}") from e
    if built is None or not getattr(built, "choices", None):
        raise _StreamUnusable("reassembled response had no choices")
    return built


async def acomplete(model: str, messages: list, *, config: Any = None,
                    fallbacks: Optional[List[str]] = None,
                    budget: Any = None, phase: str = "run",
                    stream: bool = True, cancel: Any = None,
                    on_token: Any = None, **kw):
    """
    Cancellable completion with the same cross-model fallback as
    `acompletion()`, and the same return shape whether or not it streamed.

    stream=False makes this exactly `acompletion()` plus the cancel check, so a
    caller can turn streaming off without changing anything else.
    """
    import litellm
    litellm.drop_params = True

    _raise_if_cancelled(cancel)
    kw = {k: v for k, v in kw.items() if v is not None}   # litellm dislikes None
    kw = _with_local_endpoint(kw, config)                 # local server, if configured
    chain = fallbacks if fallbacks is not None else fallback_chain(model, config)
    last_exc: Optional[Exception] = None
    waited_total = 0.0
    _attempt = 0
    while True:
        order = ordered_models(model, config, fallbacks)
        for i, m in enumerate(order):
            try:
                _t0 = time.perf_counter()
                if stream:
                    try:
                        resp = await _stream_once(m, messages, cancel, on_token, kw)
                    except _StreamUnusable as e:
                        logger.warning(f"Streaming unusable on '{m}' ({e}); "
                                       f"retrying without streaming.")
                        resp = await litellm.acompletion(model=m, messages=messages, **kw)
                else:
                    resp = await litellm.acompletion(model=m, messages=messages, **kw)
                
                if resp is None or getattr(resp, "choices", None) is None:
                    raise RuntimeError("LLM API returned an empty or malformed response (None or missing choices)")
                
                _prof_model(m, _t0, resp, phase)

                if budget is not None:
                    try:
                        budget.record(m, resp, phase=phase)
                    except Exception:
                        pass
                if m != model:
                    logger.info(f"LLM fallback: '{model}' unavailable, served by '{m}'.")
                _raise_if_cancelled(cancel)
                return resp
            except Exception as e:                       # noqa: BLE001 — classified below
                # a Stop is the user's decision, not a provider failure: never
                # "fall back" to another model because the run was cancelled
                if type(e).__name__ == "Cancelled":
                    raise
                last_exc = e
                kind = classify_failure(m, e)            # also sets the 429 cooldown
                if kind == "rate_limit":
                    _rec_llm_error(phase, m, "rate_limit", e, _attempt)
                    logger.warning(f"Model '{m}' rate-limited; cooling down "
                                   f"and falling back.")
                    continue
                if kind == "transient" and i < len(order) - 1:
                    _rec_llm_error(phase, m, "transient", e, _attempt)
                    logger.warning(f"Model '{m}' transient error "
                                   f"({type(e).__name__}); falling back.")
                    continue
                _rec_llm_error(phase, m, "fatal", e, _attempt)
                raise
        # Fell out of the loop ⇒ every model in the chain is rate-limited right
        # now. Instead of failing the whole task on what is usually a PER-MINUTE
        # limit, wait for the soonest model to come off cooldown and retry the
        # chain. Bounded by _RATE_WAIT_BUDGET and cancellable, so a daily-quota
        # wall (retry-after beyond the budget) still fails fast, and a Stop is
        # always honoured within ~0.5s.
        soon = _soonest_cooldown(chain)
        remaining = _RATE_WAIT_BUDGET - waited_total
        if soon > remaining:
            break
        # jittered so concurrent agents don't wake in the same instant and re-burst
        wait = max(1.0, min(_backoff(_attempt, retry_after=soon), remaining))
        logger.warning(f"All models rate-limited; waiting {wait:.1f}s (jittered) for a free slot, "
                       f"then retrying ({waited_total + wait:.0f}s of {_RATE_WAIT_BUDGET:.0f}s "
                       f"wait budget used).")
        await _cancellable_sleep(wait, cancel)
        waited_total += wait
        _attempt += 1
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("no model available for completion")
