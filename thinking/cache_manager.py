"""
Prompt caching.

Three things were wrong before:

1. **Thresholds were per-provider, not per-model.** Anthropic's minimum ranges
   from 512 to 4,096 tokens depending on the model; a single 1,024 constant
   silently injected useless breakpoints on some models and skipped valid ones
   on others.
2. **Only the system prompt was ever cached.** In a ReAct loop the system
   prompt is a few thousand fixed tokens while the message history grows to
   tens of thousands - which is where the money actually is. One breakpoint on
   the smallest static thing captured a fraction of the available saving.
3. **Three of the four provider branches did nothing.** They computed a token
   estimate, compared it to a threshold, and logged. No API parameter was set,
   because those providers cache implicitly - which is correct behaviour, but
   it was dressed up as a feature.

The thresholds below are DATA, deliberately: providers change them, and some
of these are newer than any given release. Correct the table, not the code.
"""
from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional, Tuple

from memory.logger import get_logger

logger = get_logger(__name__)

IMPLICIT = "implicit"     # provider caches automatically; we do nothing
EXPLICIT = "explicit"     # provider needs cache_control breakpoints from us

#: (model prefix, minimum cacheable tokens, strategy)
#: Matched longest-prefix-first, so specific entries win over family defaults.
CACHE_RULES: Tuple[Tuple[str, int, str], ...] = (
    # ---- OpenAI: automatic, in 128-token increments above the minimum ----
    ("gpt-5.6",                 1024, IMPLICIT),
    ("gpt-5.4-mini",            1024, IMPLICIT),
    ("gpt-5",                   1024, IMPLICIT),
    ("chatgpt-4o-latest",  10 ** 9, IMPLICIT),   # excluded from caching
    ("gpt-4o-mini",             1024, IMPLICIT),
    ("gpt-4o",                  1024, IMPLICIT),
    ("o1-preview",              1024, IMPLICIT),
    ("o1-mini",                 1024, IMPLICIT),
    ("o3-mini",                 1024, IMPLICIT),
    ("gpt-",                    1024, IMPLICIT),

    # ---- Anthropic: explicit cache_control, minimum varies a lot ----
    ("claude-opus-5",            512, EXPLICIT),
    ("claude-fable-5",           512, EXPLICIT),
    ("claude-mythos-5",          512, EXPLICIT),
    ("claude-mythos-preview",   2048, EXPLICIT),
    ("claude-opus-4.8",         1024, EXPLICIT),
    ("claude-opus-4.7",         2048, EXPLICIT),
    ("claude-opus-4.6",         4096, EXPLICIT),
    ("claude-opus-4.5",         4096, EXPLICIT),
    ("claude-haiku-4.5",        4096, EXPLICIT),
    ("claude-sonnet-5",         1024, EXPLICIT),
    ("claude-sonnet-4.6",       1024, EXPLICIT),
    ("claude-3-5-sonnet",       1024, EXPLICIT),
    ("claude-3-opus",           1024, EXPLICIT),
    ("claude-3-5-haiku",        2048, EXPLICIT),
    ("claude-3-haiku",          2048, EXPLICIT),
    ("claude-haiku",            2048, EXPLICIT),
    ("claude-",                 1024, EXPLICIT),

    # ---- Google Gemini: implicit from 2.5 onward ----
    ("gemini-3.7-flash",        4096, IMPLICIT),
    ("gemini-3.6-flash",        4096, IMPLICIT),
    ("gemini-3.5-flash",        4096, IMPLICIT),
    ("gemini-3.1-pro",          4096, IMPLICIT),   # up to 6144 on some endpoints
    ("gemini-3",                4096, IMPLICIT),
    ("gemini-2.5-pro",          2048, IMPLICIT),
    ("gemini-2.5-flash",        2048, IMPLICIT),
    ("gemini-2",                2048, IMPLICIT),
    ("gemini-",                 2048, IMPLICIT),

    # ---- others ----
    ("deepseek-v4",                0, IMPLICIT),   # disk-backed, caches from 0
    ("deepseek",                   0, IMPLICIT),
    ("qwen",                     256, IMPLICIT),
)

#: how many cache breakpoints a provider allows us to place
MAX_BREAKPOINTS = 4

#: Gemini 3.1 pro can require more than the family minimum on some endpoints.
#: Where a model is known to vary, we use the higher figure so a breakpoint is
#: never placed below the real minimum.
CONSERVATIVE_OVERRIDE = {"gemini-3.1-pro": 6144}


def _norm(model_name: str) -> str:
    return (model_name or "").split("/")[-1].lower()


def cache_rule(model_name: str) -> Tuple[int, str]:
    """(minimum tokens, strategy) for this model."""
    m = _norm(model_name)
    best: Optional[Tuple[str, int, str]] = None
    for prefix, minimum, strategy in CACHE_RULES:
        if m.startswith(prefix) and (best is None or len(prefix) > len(best[0])):
            best = (prefix, minimum, strategy)
    if best is None:
        return 1024, IMPLICIT              # unknown model: assume automatic
    prefix, minimum, strategy = best
    return CONSERVATIVE_OVERRIDE.get(prefix, minimum), strategy


def estimate_tokens(text: Any) -> int:
    """
    Rough token count. ~4 chars/token holds well for English and code alike.

    Only used to decide whether a block clears a threshold, and thresholds have
    slack, so an approximation is fine here - unlike accounting, where budget.py
    reads the provider's own usage numbers.
    """
    if isinstance(text, list):
        return sum(estimate_tokens(b.get("text", "") if isinstance(b, dict) else b)
                   for b in text)
    return len(text or "") // 4


def _as_blocks(content: Any) -> List[Dict[str, Any]]:
    if isinstance(content, list):
        return content
    return [{"type": "text", "text": content or ""}]


def _mark(block: Dict[str, Any]) -> Dict[str, Any]:
    block = dict(block)
    block["cache_control"] = {"type": "ephemeral"}
    return block


class PromptCacheManager:
    # kept for callers that still reference the old private name
    @staticmethod
    def _estimate_tokens(text: str) -> int:
        return estimate_tokens(text)

    @staticmethod
    def describe(model_name: str) -> str:
        minimum, strategy = cache_rule(model_name)
        return (f"{model_name}: {strategy} caching, minimum {minimum} tokens"
                if minimum < 10 ** 9 else f"{model_name}: caching unavailable")

    @staticmethod
    def extra_headers(model_name: str) -> Dict[str, str]:
        """
        No beta header is required any more - Anthropic prompt caching is GA.
        Kept so callers have one place to ask.
        """
        return {}

    @staticmethod
    def configure_messages_for_caching(messages: List[Dict[str, Any]],
                                       model_name: str) -> List[Dict[str, Any]]:
        """
        Place cache breakpoints for models that need them.

        For implicit providers this returns the messages untouched: the caching
        happens server-side and there is nothing useful to add.

        For explicit providers (Anthropic) it places up to two breakpoints:

          1. the static system prefix - stable for the whole run
          2. a ROLLING breakpoint near the end of the conversation, so the
             history accumulated so far is cached too

        The second is where the saving actually is. Appending to the end of the
        history keeps every earlier turn byte-identical, so the cached prefix
        grows with the conversation instead of being re-billed each turn.
        """
        if not messages:
            return messages

        minimum, strategy = cache_rule(model_name)
        if strategy != EXPLICIT:
            logger.debug(f"Prompt caching: {model_name} caches implicitly "
                         f"(minimum {minimum} tokens); no breakpoints needed.")
            return messages
        if minimum >= 10 ** 9:
            return messages

        messages = list(messages)

        # ---- 0. clear breakpoints left by a previous turn ----
        # This function returns a mutated list that the orchestrator writes back
        # into live history, so last turn's rolling breakpoint is still marked
        # in the middle of the conversation when we are called again. If we only
        # ever ADD marks, they accumulate one per turn and silently blow past
        # MAX_BREAKPOINTS; Anthropic then rejects the whole request and the
        # orchestrator swallows the error, so the run appears to stall after a
        # few turns. Strip every existing mark first and re-place from scratch,
        # which bounds the count at exactly what we place below (<= 2).
        for i, m in enumerate(messages):
            content = m.get("content")
            if isinstance(content, list) and any(
                    isinstance(b, dict) and "cache_control" in b for b in content):
                m = dict(m)
                m["content"] = [
                    {k: v for k, v in b.items() if k != "cache_control"}
                    if isinstance(b, dict) else b
                    for b in content
                ]
                messages[i] = m

        placed = 0

        # ---- 1. static system prefix ----
        if messages[0].get("role") == "system":
            sys_msg = messages[0]
            content = sys_msg.get("content", "")
            # A previous turn may have left the system content in block form.
            # Collapse it back to text so the same prefix logic runs every turn.
            if isinstance(content, list):
                content = "".join(
                    b.get("text", "") if isinstance(b, dict) else str(b)
                    for b in content)
            if isinstance(content, str):
                static, dynamic = content, ""
                if "<system_context>" in content:
                    head, _, tail = content.partition("<system_context>")
                    static, dynamic = head, "<system_context>" + tail
                if estimate_tokens(static) >= minimum:
                    new_sys = copy.deepcopy(sys_msg)
                    blocks = [_mark({"type": "text", "text": static})]
                    if dynamic:
                        blocks.append({"type": "text", "text": dynamic})
                    new_sys["content"] = blocks
                    messages[0] = new_sys
                    placed += 1
                else:
                    logger.debug(f"Prompt caching: system prefix "
                                 f"{estimate_tokens(static)} tokens is below the "
                                 f"{minimum}-token minimum for {model_name}; "
                                 f"no breakpoint placed.")

        # ---- 2. rolling breakpoint over the conversation ----
        # Anchor on the LAST COMPLETE turn rather than the final message: the
        # final message is about to be answered, so caching it saves nothing,
        # and re-marking a different position each call would invalidate the
        # prefix we are trying to reuse.
        anchor = None
        for i in range(len(messages) - 2, 0, -1):
            if messages[i].get("role") in ("tool", "user", "assistant"):
                anchor = i
                break

        if anchor is not None and placed < MAX_BREAKPOINTS:
            history_tokens = sum(estimate_tokens(m.get("content", ""))
                                 for m in messages[1:anchor + 1])
            if history_tokens >= minimum:
                msg = copy.deepcopy(messages[anchor])
                blocks = _as_blocks(msg.get("content"))
                if blocks and not any("cache_control" in b for b in blocks
                                      if isinstance(b, dict)):
                    blocks[-1] = _mark(blocks[-1])
                    msg["content"] = blocks
                    messages[anchor] = msg
                    placed += 1
                    logger.info(f"Prompt caching: breakpoint at message {anchor} "
                                f"covering ~{history_tokens:,} tokens of history.")

        if placed:
            logger.debug(f"Prompt caching: {placed} breakpoint(s) for {model_name}.")
        return messages
