"""When every model in the fallback chain is rate-limited at once, acomplete must
wait for the soonest cooldown and retry (a per-minute limit should pause the task,
not kill it), while still failing fast on a fatal error and honouring the wait
budget. Sleeps are mocked so the test is instant and touches no network.
"""
import types
import asyncio
import pytest

llm = pytest.importorskip("thinking.llm")


class RateLimitError(Exception):
    """Name contains 'RateLimit' → llm._is_rate_limit() treats it as a 429. The
    message carries a retryDelay so the cooldown is short."""


class FatalError(Exception):
    pass


def _resp():
    return types.SimpleNamespace(usage=None, choices=[types.SimpleNamespace(
        message=types.SimpleNamespace(content="ok"))])


def _patch_sleep(monkeypatch):
    waits = []

    async def fake_sleep(secs, cancel=None):
        waits.append(secs)                     # record, don't actually sleep

    monkeypatch.setattr(llm, "_cancellable_sleep", fake_sleep)
    return waits


def _patch_completion(monkeypatch, script):
    """script: a list of exceptions-or-None; the i-th call raises script[i] (or
    returns a resp if None). The last entry repeats."""
    calls = {"n": 0}

    async def fake(model=None, messages=None, **kw):
        i = min(calls["n"], len(script) - 1)
        calls["n"] += 1
        item = script[i]
        if item is not None:
            raise item
        return _resp()

    import litellm
    monkeypatch.setattr(litellm, "acompletion", fake)
    return calls


def test_waits_then_succeeds_after_ratelimit(monkeypatch):
    llm._COOLDOWN.clear()
    waits = _patch_sleep(monkeypatch)
    # pass 1: m1 429, m2 429  → wait → pass 2: m1 succeeds
    calls = _patch_completion(monkeypatch, [
        RateLimitError("429 rate limit; retryDelay: 2s"),
        RateLimitError("429 rate limit; retryDelay: 2s"),
        None,
    ])
    resp = asyncio.run(llm.acomplete("m1", [{"role": "user", "content": "hi"}],
                                     fallbacks=["m1", "m2"], stream=False))
    assert resp is not None and calls["n"] >= 3
    assert waits, "expected at least one wait when the whole chain was rate-limited"


def test_fatal_error_fails_fast_without_waiting(monkeypatch):
    llm._COOLDOWN.clear()
    waits = _patch_sleep(monkeypatch)
    _patch_completion(monkeypatch, [FatalError("bad request 400")])
    with pytest.raises(FatalError):
        asyncio.run(llm.acomplete("m1", [{"role": "user", "content": "hi"}],
                                  fallbacks=["m1", "m2"], stream=False))
    assert not waits, "a fatal error must not trigger the rate-limit wait"


def test_gives_up_when_cooldown_exceeds_budget(monkeypatch):
    llm._COOLDOWN.clear()
    waits = _patch_sleep(monkeypatch)
    # retryDelay is capped at _MAX_COOLDOWN (120) which is > _RATE_WAIT_BUDGET (90),
    # so the soonest slot is beyond the budget → fail fast, no pointless sleeping.
    _patch_completion(monkeypatch, [RateLimitError("429; retryDelay: 120s")])
    with pytest.raises(RateLimitError):
        asyncio.run(llm.acomplete("m1", [{"role": "user", "content": "hi"}],
                                  fallbacks=["m1", "m2"], stream=False))
    assert not waits, "should not sleep when the soonest slot is past the wait budget"


def test_wait_budget_is_bounded(monkeypatch):
    llm._COOLDOWN.clear()
    waits = _patch_sleep(monkeypatch)
    # every call rate-limits with a short delay → it keeps waiting, but only until
    # the total wait budget is spent, then raises. Bounded, never infinite.
    _patch_completion(monkeypatch, [RateLimitError("429; retryDelay: 2s")])
    with pytest.raises(RateLimitError):
        asyncio.run(llm.acomplete("m1", [{"role": "user", "content": "hi"}],
                                  fallbacks=["m1", "m2"], stream=False))
    assert sum(waits) <= llm._RATE_WAIT_BUDGET + 2.0, f"waited {sum(waits)}s, over budget"


def test_local_endpoint_injection():
    """api_base (a local Ollama/LM Studio/llama.cpp server) is threaded into the
    litellm kwargs so generation runs locally — the one wire that lets Aeve run
    with no API spend. Empty/absent config leaves the call untouched, and an
    explicit key is never overridden."""
    import types
    cfg = lambda base: types.SimpleNamespace(api_base=base)
    r = llm._with_local_endpoint({}, cfg("http://127.0.0.1:11434"))
    assert r["api_base"] == "http://127.0.0.1:11434" and r["api_key"] == "sk-local"
    assert llm._with_local_endpoint({}, cfg("")) == {}          # no endpoint → hosted
    assert llm._with_local_endpoint({}, None) == {}
    assert llm._with_local_endpoint({"api_key": "real"}, cfg("http://x"))["api_key"] == "real"


def test_real_cancellable_sleep_runs():
    """Exercise the REAL _cancellable_sleep (the other tests mock it). This is the
    path that raised `name 'asyncio' is not defined` in production because the
    module never imported asyncio — mocking the sleep hid it. A tiny real sleep
    catches a missing import or a typo in that function directly."""
    import time as _t
    t0 = _t.monotonic()
    asyncio.run(llm._cancellable_sleep(0.05))
    assert _t.monotonic() - t0 >= 0.04


if __name__ == "__main__":
    print("run via pytest")
