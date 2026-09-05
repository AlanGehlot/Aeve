"""
Deciding how much machinery a turn actually needs.

Three modes:

  CHAT   greeting, thanks, meta-question about Aeve itself, or a follow-up
         that is pure conversation. One cheap call, no tools, no matrix.
  ASK    a question ABOUT the code that needs reading but not writing.
         Research tools, no trade-off matrix, no execution phase.
  TASK   the user wants something changed. Full pipeline.

Uses the fast router model to classify the user's intent.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

from memory.logger import get_logger

logger = get_logger(__name__)

CHAT, ASK, TASK = "chat", "ask", "task"

#: how much thinking a TASK turn gets before execution
DIRECT, DELIBERATE = "direct", "deliberate"


# --------------------------------------------------------------------------- #
# Deterministic signals
#
# These are DATA, not regex literals: each list below is the vocabulary, and the
# pattern is compiled from it. Adding a verb or an artifact noun is a one-word
# edit, and every consumer sees it at once.
#
# They exist as a PUBLIC api (`is_greenfield`, `heuristic_mode`,
# `heuristic_depth`) because other modules genuinely need the same answer.
# `planner.wants_plan` used to reach in and import the private compiled objects
# (`triage._SMALL_FIX`, `triage._CREATE_VERB`, ...) inside a bare
# `except Exception`. When those names were removed from this module, every one
# of those lookups raised AttributeError, the except swallowed it, and
# `wants_plan` silently fell through to a crude verb regex that matched "write a
# test for the existing parser" and "make the tests pass" -- so the greenfield
# DAG fired on tasks that were not greenfield at all. Cross-module reads go
# through the functions below now, and the fallbacks are gone: if a signal
# cannot be computed, that is a bug and it raises.
# --------------------------------------------------------------------------- #
CREATE_VERBS = ("create", "build", "make", "write", "implement", "generate",
                "scaffold", "add", "set up", "setup", "start", "develop")

#: nouns that are almost always a NEW self-contained artifact
NEW_ARTIFACT_STRONG = ("app", "application", "game", "script", "tool", "cli",
                       "website", "web site", "webpage", "web page", "server",
                       "bot", "api", "library", "package", "demo", "prototype",
                       "dashboard", "clone", "simulator", "engine", "parser",
                       "scraper")

#: nouns that are new only when paired with an explicit newness word
NEW_ARTIFACT_WEAK = ("file", "module", "class", "function", "component",
                     "endpoint", "page", "command", "test", "suite")

NEWNESS = ("new", "from scratch", "greenfield", "brand new", "fresh",
           "blank", "empty")

#: a change so small that ceremony costs more than it saves
SMALL_FIX = ("typo", "rename", "bump", "one-liner", "one liner", "small fix",
             "quick fix", "tiny fix", "change the version", "update the version",
             "fix the spelling", "add a comment", "remove a comment")

#: phrasing that points at code ALREADY on disk -- never greenfield
EXISTING_CODE_REF = ("existing", "current", "already", "the codebase", "our code",
                     "this repo", "this project", "refactor", "migrate", "port",
                     "upgrade", "debug", "why does", "why is", "broken", "failing",
                     "regression", "the bug")

#: real design choices / breadth -- earns the deliberate path
DELIBERATE_SIGNALS = ("architecture", "design", "trade-off", "tradeoff",
                      "across", "several files", "multiple files", "refactor",
                      "restructure", "which approach", "best way", "should we")

#: pure conversation -- no code needs reading or writing
CHAT_OPENERS = ("hi", "hey", "hello", "yo", "sup", "thanks", "thank you", "ty",
                "cheers", "ok", "okay", "cool", "nice", "got it", "great",
                "good morning", "good evening", "gm", "bye", "goodbye")


def _words(items) -> str:
    """Alternation that respects multi-word phrases and word boundaries."""
    return "|".join(re.escape(w).replace(r"\ ", r"\s+") for w in items)


def _compile(items) -> "re.Pattern":
    return re.compile(rf"\b({_words(items)})\b", re.IGNORECASE)


_POLITE_PREFIX = re.compile(
    r"^\s*(please|pls|plz|hey|hi|ok|okay|now|then|also|and|could you|can you|"
    r"would you|i want you to|i'd like you to|let's|lets)\b[\s,:-]*",
    re.IGNORECASE)

_CREATE_VERB = _compile(CREATE_VERBS)
_NEW_ARTIFACT_STRONG = _compile(NEW_ARTIFACT_STRONG)
_NEW_ARTIFACT_WEAK = _compile(NEW_ARTIFACT_WEAK)
_NEWNESS = _compile(NEWNESS)
_SMALL_FIX = _compile(SMALL_FIX)
_EXISTING_CODE_REF = _compile(EXISTING_CODE_REF)
_DELIBERATE_SIGNALS = _compile(DELIBERATE_SIGNALS)
_CHAT_ONLY = re.compile(
    rf"^\s*({_words(CHAT_OPENERS)})[\s!.,?]*$", re.IGNORECASE)


def strip_politeness(task: str) -> str:
    """"please build a game" -> "build a game". Signals match the real ask."""
    text = (task or "").strip()
    prev = None
    while prev != text:                       # "hey, could you please ..." nests
        prev = text
        text = _POLITE_PREFIX.sub("", text, count=1)
    return text.strip()


def is_greenfield(task: str) -> bool:
    """True when the task builds something NEW and self-contained.

    This is the single definition of "greenfield" in the codebase. The planner
    uses it to decide whether a plan is worth drafting, and core.py uses it to
    decide whether a build is DAG-shaped. Both asking the same function is the
    point: when they drifted apart, a bug report routed into the greenfield file
    generator and it rewrote working files from scratch.
    """
    core = strip_politeness(task)
    if not core:
        return False
    if _EXISTING_CODE_REF.search(core):       # points at code already on disk
        return False
    if _SMALL_FIX.search(core) and not _DELIBERATE_SIGNALS.search(core):
        return False
    if not _CREATE_VERB.search(core):
        return False
    if _NEW_ARTIFACT_STRONG.search(core):
        return True
    return bool(_NEW_ARTIFACT_WEAK.search(core) and _NEWNESS.search(core))


def heuristic_mode(task: str) -> Optional[str]:
    """CHAT for an obvious greeting, else None (ask the router).

    A bare "hi" does not need a model call to classify. Returning None means
    "not obvious" -- never a guess, because guessing TASK wrongly is the one
    failure mode that silently does no work.
    """
    text = (task or "").strip()
    if not text:
        return None
    return CHAT if _CHAT_ONLY.match(text) else None


def heuristic_depth(task: str) -> Optional[str]:
    """DIRECT when the task is plainly self-contained, else None.

    Deliberately one-sided: it can shortcut to DIRECT, and it never shortcuts to
    DELIBERATE -- an ambiguous turn goes to the router, whose default is the
    thorough path.
    """
    core = strip_politeness(task)
    if not core:
        return None
    if _DELIBERATE_SIGNALS.search(core) or _EXISTING_CODE_REF.search(core):
        return None
    if is_greenfield(core):
        return DIRECT
    if _SMALL_FIX.search(core):
        return DIRECT
    return None

_ROUTE_PROMPT = """\
Classify the user's latest message for a coding agent. Answer with ONE label.

chat            - social, or about the assistant itself. No code involved.
ask             - a question about the codebase: read files, change nothing.
task-direct     - change something self-contained: create a new file/app/game,
                  a small scoped fix, or explicit instructions to follow.
task-deliberate - change something that first needs understanding existing
                  code, spans several files, or has real design choices.

Recent conversation:
%(history)s

Latest message: %(task)s

One label (chat, ask, task-direct, or task-deliberate):"""

_CLASSIFY_PROMPT = """\
Classify the user's latest message for a coding agent. Answer with ONE word.

chat - social, or a question about the assistant itself. No code needs reading.
ask  - a question about the codebase. Files must be READ, but nothing changed.
task - the user wants code, files or configuration CHANGED.

Recent conversation:
%(history)s

Latest message: %(task)s

One word (chat, ask, or task):"""


async def route(task: str, history: Optional[List[Dict[str, str]]] = None,
                model: Optional[str] = None, budget=None,
                deliberation: str = "auto") -> Tuple[str, Optional[str]]:
    """
    (mode, depth) in at most ONE model call.
    """
    def _settled_depth(d: str) -> str:
        if deliberation == "always":
            return DELIBERATE
        if deliberation == "never":
            return DIRECT
        return d

    if not model:
        return TASK, _settled_depth(DELIBERATE)

    if "force it to use dag system" in (task or "").lower() or "force dag" in (task or "").lower():
        return TASK, DELIBERATE

    # Cheap deterministic short-circuits, tried BEFORE the router call. Each one
    # only fires when the answer is not in doubt, so "hi" costs zero routing
    # tokens and a plain greenfield build skips a round trip. Neither can
    # shortcut to TASK or to DELIBERATE: the conservative direction is always
    # "ask the router", because silently doing no work is the worst outcome.
    if heuristic_mode(task) == CHAT:
        logger.info("Triage: chat (deterministic — no router call)")
        return CHAT, None
    _fast = heuristic_depth(task)
    if _fast == DIRECT and deliberation == "auto":
        logger.info("Triage: task/direct (deterministic — no router call)")
        return TASK, DIRECT

    recent = ""
    for msg in (history or [])[-4:]:
        role = msg.get("role", "")
        content = (msg.get("content") or "")[:200].replace("\n", " ")
        recent += f"{role}: {content}\n"

    try:
        from thinking.llm import acompletion
        resp = await acompletion(
            model,
            messages=[{"role": "user", "content": _ROUTE_PROMPT % {
                "history": recent or "(none)", "task": task}}],
            temperature=0.0, max_tokens=6)
        if budget is not None:
            try:
                budget.record(model, resp, phase="triage")
            except Exception:
                pass
        answer = (resp.choices[0].message.content or "").strip().lower()
        
        # Directly trust the LLM output without overrides
        if CHAT in answer and "task" not in answer:
            logger.info(f"Triage: {CHAT} (router said {answer!r})")
            return CHAT, None
        if ASK in answer and "task" not in answer:
            logger.info(f"Triage: {ASK} (router said {answer!r})")
            return ASK, None
            
        d = DIRECT if DIRECT in answer else DELIBERATE
        logger.info(f"Triage: task/{d} (router said {answer!r})")
        return TASK, _settled_depth(d)
    except Exception as e:
        logger.warning(f"Triage router failed ({e}); treating as a full task.")
        return TASK, _settled_depth(DELIBERATE)


async def classify(task: str, history: Optional[List[Dict[str, str]]] = None,
                   model: Optional[str] = None, budget=None) -> str:
    """
    Route one turn. Falls back to TASK if the model fails.
    """
    if not model:
        return TASK

    recent = ""
    for msg in (history or [])[-4:]:
        role = msg.get("role", "")
        content = (msg.get("content") or "")[:200].replace("\n", " ")
        recent += f"{role}: {content}\n"

    try:
        from thinking.llm import acompletion
        resp = await acompletion(
            model,
            messages=[{"role": "user", "content": _CLASSIFY_PROMPT % {
                "history": recent or "(none)", "task": task}}],
            temperature=0.0, max_tokens=4)
        if budget is not None:
            try:
                budget.record(model, resp, phase="triage")
            except Exception:
                pass
        answer = (resp.choices[0].message.content or "").strip().lower()
        
        # Directly trust the LLM output without overrides
        for mode in (TASK, ASK, CHAT):        # longest/most-specific first
            if mode in answer:
                logger.info(f"Triage: {mode} (classifier said {answer!r})")
                return mode
    except Exception as e:
        logger.warning(f"Triage classifier failed ({e}); treating as a task.")
    return TASK

# --------------------------------------------------------------------------- #
# The fast path
# --------------------------------------------------------------------------- #

_CHAT_SYSTEM = """\
You are Aeve, a coding agent working in the user's repository.

You are answering a conversational turn - no code needs to be read or changed
for this one. Reply directly and briefly, in plain prose. Do not describe your
own phases, do not produce headings, do not offer a numbered menu of things you
could do, and do not output any completion marker.

You have NO tools on this turn. Never write a tool call, in any syntax, as
text. If the request actually needs code read or written, say so in one short
sentence instead - the system will re-run the turn with tools attached.

If the user asks what you can do, answer in one or two sentences.
%(rules)s"""

_TOOL_CALL_TEXT = re.compile(
    r"<\|?tool_call(_start)?\|?>|<tool_call>|</tool_call>|"
    r"<\|python_tag\|>|<function_call>|"
    r"\[(write|read|bash|edit|aeve_edit|write_file|create_file)\s*\("
    r"\s*(path|file|filename|command)\s*=",
    re.IGNORECASE)

def looks_like_tool_attempt(text: str) -> bool:
    """True when a toolless reply tried to invoke a tool in plain text."""
    return bool(text) and bool(_TOOL_CALL_TEXT.search(text))


async def chat_reply(task: str, history: Optional[List[Dict[str, str]]] = None,
                     model: Optional[str] = None, project_rules: str = "",
                     budget=None) -> str:
    """
    One call, no tools, no matrix, no execution loop.
    """
    if not model:
        return "I'm Aeve, a coding agent for this project. What would you like to work on?"

    rules = f"\nProject rules you must respect:\n{project_rules}" if project_rules else ""
    messages = [{"role": "system", "content": _CHAT_SYSTEM % {"rules": rules}}]
    # Limit to the last 10 messages so the LLM doesn't get distracted by ancient arguments
    for msg in (history or [])[-10:]:
        if msg.get("role") in ("user", "assistant") and msg.get("content"):
            messages.append({"role": msg["role"], "content": msg["content"]})
    messages.append({"role": "user", "content": task})

    try:
        from thinking.llm import acompletion
        resp = await acompletion(model, messages=messages, temperature=0.3)
        if budget is not None:
            try:
                budget.record(model, resp, phase="chat")
            except Exception:
                pass
        return (resp.choices[0].message.content or "").strip() or \
            "I'm here - what would you like to work on?"
    except Exception as e:
        logger.error(f"Chat reply failed: {e}")
        return f"Error: could not generate a reply - {e}"
