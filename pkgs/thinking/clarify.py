"""
Clarification: deciding when the agent should stop and ask.

Previously this was one self-reported boolean on the trade-off matrix -
`is_ambiguous` - which the model set at its own discretion, once, at the end of
research. Models under-ask by default, so in practice it almost never fired,
and when it did the question arrived after all the investigation was already
paid for.

Two changes:

* **Triggers are concrete.** "Ask if ambiguous" is not actionable; "ask if
  making the tests pass would require editing the tests" is. The list lives in
  prompts.XML_ASK_RULES for the model, and the same conditions are checked here
  in code for the cases we can detect ourselves.

* **Questions are typed.** A request for a DECISION, for INFORMATION, and for
  APPROVAL are three different interactions with different defaults. Collapsing
  them into one free-text prompt is why the approval path ended up returning
  "y" - a UI that cannot tell a risk confirmation from a preference question
  has no safe default to fall back on.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

DECISION = "decision"        # the user must choose; work cannot proceed correctly without it
INFORMATION = "information"  # something not discoverable in the repo
APPROVAL = "approval"        # about to do something risky or irreversible

#: what happens if nobody answers
SAFE_DEFAULT = {
    DECISION: None,          # block - guessing produces the wrong change
    INFORMATION: None,       # block - guessing produces the wrong change
    APPROVAL: "no",          # refuse - the safe answer to an unanswered risk
}


@dataclass
class Question:
    kind: str
    text: str
    options: List[str] = field(default_factory=list)
    recommended: Optional[str] = None
    context: str = ""
    proceed_option: Optional[str] = None   # the answer that means "yes, do the edit"

    def to_payload(self) -> Dict[str, Any]:
        return {"kind": self.kind, "question": self.text,
                "options": self.options, "recommended": self.recommended,
                "context": self.context}

    def render(self) -> str:
        out = [self.text]
        if self.context:
            out.append(self.context)
        for i, opt in enumerate(self.options, 1):
            mark = "  (recommended)" if opt == self.recommended else ""
            out.append(f"  {i}. {opt}{mark}")
        return "\n".join(out)

    @property
    def default_answer(self) -> Optional[str]:
        if self.kind == APPROVAL:
            return SAFE_DEFAULT[APPROVAL]
        if self.recommended:
            return None      # a recommendation is not consent; still block
        return None


# --------------------------------------------------------------------------- #
# Conditions we can detect without asking the model
# --------------------------------------------------------------------------- #

#: touching these is rarely what a narrow request meant
SENSITIVE_PATH_HINTS = (
    "migration", "migrations", "schema.sql", "alembic",
    ".github/workflows", "dockerfile", "docker-compose",
    "requirements.txt", "pyproject.toml", "package.json", "go.mod", "cargo.toml",
    ".env", "settings.py", "config.py", "terraform",
)

_TEST_PATH = re.compile(r"(^|/)(tests?|spec)/|(^|/)test_[^/]+$|_test\.[a-z]+$|\.spec\.[a-z]+$")


def is_test_path(path: str) -> bool:
    return bool(_TEST_PATH.search((path or "").replace("\\", "/").lower()))


def edit_needs_confirmation(path: str, search_block: str, replace_block: str,
                            task: str = "") -> Optional[Question]:
    """
    Inspect a proposed edit for the situations the prompt says to ask about.

    Returns a Question when the agent should stop, otherwise None. This is a
    backstop for the cases that are cheap to detect mechanically - the model is
    still expected to ask about the ones that need judgement.
    """
    p = (path or "").replace("\\", "/").lower()
    t = (task or "").lower()

    # Editing tests to make tests pass. The old guard was inverted: it skipped
    # the question whenever the WORD "test" appeared in the task, so "make the
    # failing tests pass" — the exact anti-pattern this exists to catch — was
    # never confirmed, while "update assertions in test_user.py" (which names
    # no bare "test" word) was blocked (O-4). What actually legitimises a test
    # edit is the task naming a test file, or asking for test work as the
    # OBJECT ("fix the tests") — not mentioning tests as the GOAL ("make the
    # tests pass").
    if is_test_path(p):
        names_test_file = bool(re.search(
            r"\btest_\w+\.\w+|\w+_test\.\w+|\.spec\.\w+|(^|[\s/\\])tests?/", t))
        pass_intent = bool(re.search(
            r"\btests?\b[^.]{0,30}\b(pass(es|ing)?|green)\b|"
            r"\b(pass|green)\b[^.]{0,30}\btests?\b", t))
        asks_test_work = bool(re.search(
            r"\b(write|add|create|update|edit|modify|fix|adjust|change|"
            r"refactor|extend|improve|clean\s*up|delete|remove|repair)\b"
            r"[^.]{0,40}\btests?\b", t))
        legitimate = names_test_file or (asks_test_work and not pass_intent)
        if not legitimate:
            return Question(
                DECISION,
                f"This change edits a test file ({path}), but the task did not ask "
                f"for test changes.",
                options=["Change the implementation instead",
                         "Yes, the test itself is wrong - edit it"],
                recommended="Change the implementation instead",
                proceed_option="Yes, the test itself is wrong - edit it",
                context="Editing tests to make them pass hides the failure rather "
                        "than fixing it.")

    # infrastructure and dependency surfaces
    for hint in SENSITIVE_PATH_HINTS:
        if hint in p:
            return Question(
                APPROVAL,
                f"This change touches {path}, which affects builds, deployment "
                f"or dependencies beyond this task.",
                options=["Apply it", "Skip it"],
                recommended="Apply it" if hint in p and "env" not in hint else "Skip it",
                proceed_option="Apply it",
                context="Changes here affect other people's environments.")

    # large deletions
    removed = len([l for l in (search_block or "").split("\n") if l.strip()])
    added = len([l for l in (replace_block or "").split("\n") if l.strip()])
    if removed >= 30 and added < removed / 3:
        return Question(
            DECISION,
            f"This removes {removed} lines from {path} and replaces them with "
            f"{added}.",
            options=["Yes, delete it", "No, keep it and change something else"],
            recommended="No, keep it and change something else",
            proceed_option="Yes, delete it",
            context="Large deletions of working code are usually a "
                    "misunderstanding of the request.")

    return None


def signature_changed(search_block: str, replace_block: str) -> Optional[str]:
    """The name of a function/class whose signature this edit alters, if any."""
    sig = re.compile(r"^\s*(?:async\s+)?(?:def|function|class|fn|func)\s+(\w+)\s*\(([^)]*)\)",
                     re.M)
    before = {m.group(1): m.group(2).strip() for m in sig.finditer(search_block or "")}
    after = {m.group(1): m.group(2).strip() for m in sig.finditer(replace_block or "")}
    for name, params in before.items():
        if name in after and after[name] != params:
            return name
    return None


def public_signature_question(name: str, path: str) -> Question:
    return Question(
        DECISION,
        f"This changes the signature of `{name}` in {path}.",
        options=["Change it and update all callers",
                 "Keep the existing signature and add a new function",
                 "Change it without updating callers"],
        recommended="Change it and update all callers",
        proceed_option="Change it and update all callers",
        context="Other code may depend on the current signature.")


# --------------------------------------------------------------------------- #
# The ask gate
#
# Asking SUSPENDS the run; it does not end it. The previous callback awaited an
# Event with no timeout, so a closed browser tab hung the request forever, and
# the string variant simply returned "y".
# --------------------------------------------------------------------------- #

import asyncio


class AskGate:
    """
    One pending question at a time, with a resumable wait.

    A question that goes unanswered for `soft_timeout` is re-presented rather
    than abandoned - a UI that reconnected after the question was posted would
    otherwise never see it. Only after `hard_timeout` does the gate fall back
    to the type's safe default, and for decision/information there is no safe
    default, so it reports that it could not proceed instead of inventing one.
    """

    def __init__(self, present, soft_timeout: float = 120.0,
                 hard_timeout: float = 900.0):
        self._present = present          # async fn(payload) -> Optional[str]
        self.soft_timeout = soft_timeout
        self.hard_timeout = hard_timeout
        self.pending: Optional[Question] = None

    @staticmethod
    def parse_answer(answer: str, q: Question) -> Optional[str]:
        """Accept a number, an exact option, or a prefix of one."""
        if answer is None:
            return None
        a = str(answer).strip()
        if not a:
            return None
        if a.isdigit() and q.options:
            i = int(a) - 1
            if 0 <= i < len(q.options):
                return q.options[i]
        low = a.lower()
        for opt in q.options:
            if low == opt.lower() or opt.lower().startswith(low) and len(low) > 3:
                return opt
        # A plain "yes" to a question with a proceed_option IS approval of that
        # option. Canonicalising it to the literal string "yes" made the
        # obvious human answer to a risk prompt read as a REJECTION downstream
        # (`"yes" == "Apply it"` → False), so typing yes blocked the edit and
        # told the model 'The user chose: "yes". Do not apply this edit.' (H-2)
        if low in ("y", "yes", "approve", "approved", "ok", "go ahead", "do it"):
            if q.proceed_option:
                return q.proceed_option
            if q.kind == APPROVAL:
                return "yes"
        if q.kind == APPROVAL and low in ("n", "no", "deny", "denied", "cancel"):
            return "no"
        return a                          # free text is a valid answer too

    async def ask(self, q: Question) -> Dict[str, Any]:
        """
        -> {"answer": str|None, "resolved": bool, "reason": str}

        The caller decides what to do with an unresolved question; the gate
        never guesses on the caller's behalf.
        """
        self.pending = q
        waited = 0.0
        try:
            while waited < self.hard_timeout:
                try:
                    raw = await asyncio.wait_for(self._present(q.to_payload()),
                                                 timeout=self.soft_timeout)
                except asyncio.TimeoutError:
                    waited += self.soft_timeout
                    continue              # re-present; the UI may have reconnected
                except Exception as e:
                    return {"answer": None, "resolved": False,
                            "reason": f"could not reach the user: {e}"}
                parsed = self.parse_answer(raw, q)
                if parsed is not None:
                    return {"answer": parsed, "resolved": True, "reason": ""}
                waited += self.soft_timeout

            default = SAFE_DEFAULT.get(q.kind)
            if default is not None:
                return {"answer": default, "resolved": True,
                        "reason": f"no answer within {self.hard_timeout:.0f}s; "
                                  f"applied the safe default for an {q.kind}"}
            return {"answer": None, "resolved": False,
                    "reason": f"no answer within {self.hard_timeout:.0f}s, and a "
                              f"{q.kind} has no safe default - guessing would "
                              f"produce the wrong change"}
        finally:
            self.pending = None


def question_from_tool_args(args: Dict[str, Any]) -> Question:
    """Build a Question from an ask_user tool call, tolerating a bare string."""
    kind = (args.get("kind") or DECISION).lower()
    if kind not in (DECISION, INFORMATION, APPROVAL):
        kind = DECISION
    options = [str(o) for o in (args.get("options") or []) if str(o).strip()]
    if not options:
        options = ["Yes", "No"] if kind == APPROVAL else []
    return Question(kind=kind, text=str(args.get("question", "")).strip(),
                    options=options[:4],
                    recommended=args.get("recommended"),
                    context=str(args.get("context") or ""))
