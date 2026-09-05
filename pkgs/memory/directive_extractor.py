"""
Extracts standing instructions from a finished task.

The hard part is not extraction, it is restraint. Almost everything a user says
is about the task in front of them; only a small slice is a rule meant to
outlive it. Capturing task content as a permanent rule poisons every later run,
so the extractor is deliberately biased toward returning nothing.

  STANDING (capture)      "stop hardcoding paths, always read from config"
                          "from now on put a comment header on every file"
                          "never touch the migrations folder"
                          "we use tabs in this repo"

  ONE-OFF (ignore)        "add a retry to this function"
                          "the bug is in parse_http_date"
                          "use 5 retries here"

Each rule must be backed by a short verbatim quote from the user, which makes
the result auditable and makes invented rules easy to spot.
"""
import json
import re

from memory.logger import get_logger

logger = get_logger(__name__)

SYSTEM = """You extract STANDING INSTRUCTIONS from a software task transcript.

A standing instruction is a rule the user wants applied to ALL FUTURE work,
not just the task at hand. Capture one only when the user's own words show
durable intent - phrases like "from now on", "always", "never", "stop doing",
"in this project we", "going forward", "every time".

Do NOT capture:
- anything describing what to do in THIS task
- facts about the codebase, bugs, or file locations
- your own suggestions, or things the user merely agreed to once
- restatements of rules already listed as existing

Return STRICT JSON, no prose:
{"directives": [{"text": "<imperative rule, one sentence>",
                 "quote": "<short verbatim quote from the user>"}]}

Return {"directives": []} when nothing qualifies. That is the common case and
is always an acceptable answer. Never invent a rule to seem useful."""


def _user_turns(messages, limit=12):
    out = []
    for m in messages:
        if isinstance(m, dict) and m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, str) and c.strip():
                out.append(c.strip())
    return out[-limit:]


def _parse(raw):
    if not raw:
        return []
    m = re.search(r"\{.*\}", raw, re.DOTALL)
    if not m:
        return []
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return []
    out = []
    for d in data.get("directives", []) or []:
        text = (d.get("text") or "").strip()
        quote = (d.get("quote") or "").strip()
        if 8 < len(text) < 300:
            out.append((text, quote))
    return out


async def extract_directives(messages, store, model, max_new=3):
    """
    messages : the conversation for the finished task
    store    : DirectiveStore - existing rules are shown so they aren't re-added
    model    : litellm model string (use the cheap/fast one)
    -> list of ids actually added
    """
    turns = _user_turns(messages)
    if not turns:
        return []

    existing = [d.text for d in store.load()]
    user_block = "\n\n".join(f"USER: {t}" for t in turns)
    existing_block = ("\nRULES ALREADY RECORDED (do not repeat these):\n"
                      + "\n".join(f"- {e}" for e in existing)) if existing else ""

    try:
        from thinking.llm import acompletion
        resp = await acompletion(
            model,
            messages=[{"role": "system", "content": SYSTEM},
                      {"role": "user",
                       "content": f"{user_block}\n{existing_block}\n\nExtract standing instructions."}],
            temperature=0,
            max_tokens=500)
        raw = resp.choices[0].message.content
    except Exception as e:
        logger.warning(f"Directive extraction skipped: {e}")
        return []

    added = []
    for text, quote in _parse(raw)[:max_new]:
        # a rule with no supporting quote is almost always invented
        if not quote:
            logger.info(f"Directive dropped (no supporting quote): {text[:60]}")
            continue
        rid = store.add(text, quote=quote)
        if rid:
            added.append(rid)
            logger.info(f"Learned directive {rid}: {text}")
    return added
