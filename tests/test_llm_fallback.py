"""
Tests for the resilient completion wrapper (thinking/llm.py).

The bug it fixes: every internal call used a free-tier Gemini router model, so
when its 20/day quota ran out a plain "hi" hard-failed with "could not generate
a reply" — and switching the thinking model to OpenRouter/Claude did not help
because these calls never used it. No real API: litellm.acompletion is stubbed.
"""
import asyncio
import sys
import os
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import litellm
from thinking import llm


class _RLE(Exception):
    pass


def _resp(text):
    msg = types.SimpleNamespace(message=types.SimpleNamespace(content=text))
    return types.SimpleNamespace(choices=[msg], usage={"prompt_tokens": 5,
                                                       "completion_tokens": 1})


class _Cfg:
    router_model = "gemini/gemini-3.6-flash"
    thinking_model = "openrouter/openrouter/free"
    flagship_model = "anthropic/claude-sonnet-5"
    editor_model = ""


def _install(fn):
    litellm.acompletion = fn


def setup_function(_):
    # clear cooldowns between tests
    llm._COOLDOWN.clear()


def test_rate_limited_primary_falls_back():
    async def fake(model=None, messages=None, **kw):
        if model == "gemini/gemini-3.6-flash":
            raise _RLE('429 RESOURCE_EXHAUSTED quota "retryDelay": "50s"')
        return _resp(f"by {model}")
    _install(fake)
    r = asyncio.run(llm.acompletion("gemini/gemini-3.6-flash", [{"role": "user",
                    "content": "hi"}], config=_Cfg()))
    assert r.choices[0].message.content == "by openrouter/openrouter/free"


def test_cooldown_skips_exhausted_model_next_call():
    tried = []

    async def fake(model=None, messages=None, **kw):
        tried.append(model)
        if model == "gemini/gemini-3.6-flash":
            raise _RLE("429 quota exceeded")
        return _resp("ok")
    _install(fake)
    cfg = _Cfg()
    asyncio.run(llm.acompletion(cfg.router_model, [{"role": "user", "content": "a"}], config=cfg))
    tried.clear()
    asyncio.run(llm.acompletion(cfg.router_model, [{"role": "user", "content": "b"}], config=cfg))
    assert "gemini/gemini-3.6-flash" not in tried, "exhausted model should be skipped"


def test_non_transient_error_is_raised_not_masked():
    async def fake(model=None, messages=None, **kw):
        raise ValueError("invalid request: bad schema")
    _install(fake)
    with pytest.raises(ValueError):
        asyncio.run(llm.acompletion("m", [{"role": "user", "content": "x"}],
                                    fallbacks=["m"]))


def test_all_exhausted_raises_last_error():
    async def fake(model=None, messages=None, **kw):
        raise _RLE("429 quota")
    _install(fake)
    with pytest.raises(_RLE):
        asyncio.run(llm.acompletion("a", [{"role": "user", "content": "x"}],
                                    fallbacks=["a", "b"]))


def test_transient_error_falls_back_then_succeeds():
    async def fake(model=None, messages=None, **kw):
        if model == "a":
            raise TimeoutError("connection error / temporarily unavailable")
        return _resp("recovered")
    _install(fake)
    r = asyncio.run(llm.acompletion("a", [{"role": "user", "content": "x"}],
                                    fallbacks=["a", "b"]))
    assert r.choices[0].message.content == "recovered"


def test_budget_records_the_model_that_served():
    recorded = {}

    class _Budget:
        def record(self, model, resp, phase="run"):
            recorded["model"] = model

    async def fake(model=None, messages=None, **kw):
        if model == "gemini/gemini-3.6-flash":
            raise _RLE("429 quota")
        return _resp("ok")
    _install(fake)
    asyncio.run(llm.acompletion("gemini/gemini-3.6-flash",
                                [{"role": "user", "content": "x"}],
                                config=_Cfg(), budget=_Budget(), phase="chat"))
    assert recorded["model"] == "openrouter/openrouter/free"


def test_fallback_chain_dedups_and_orders():
    chain = llm.fallback_chain("gemini/gemini-3.6-flash", _Cfg())
    assert chain[0] == "gemini/gemini-3.6-flash"
    assert "openrouter/openrouter/free" in chain
    assert len(chain) == len(set(chain))
