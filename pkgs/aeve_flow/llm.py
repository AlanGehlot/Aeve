"""
Pluggable LLM layer. The pipeline uses two roles with different jobs:

    BIG model   -> plan_fixes(divergences, intent)  : decompose the overlap's
                   findings into small, concrete fix-tasks. This is the reasoning
                   step; keep it on your strongest model.

    SMALL model -> write_fix(task, source)          : generate the actual snippet
                   for one bounded task. This is the "follow orders + emit code"
                   step the 1B is for.

Everything is behind a tiny interface so the whole flow runs with `MockLLM`
(deterministic, zero downloads) for testing, and you swap in `OllamaClient` or
`OpenAICompatClient` once your local model is up. The mock is not a toy: it
encodes the SAME contract the real models must honour, so a green test with the
mock means the wiring is correct and only model quality is unverified.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import List, Optional, Protocol

from .overlap import Finding, VALUE_DIVERGENCE, MISSING
from .intent import Intent


@dataclass
class FixTask:
    """One bounded instruction from the big model to the small model."""
    finding_id: str
    instruction: str            # e.g. "In the branch at line 12, change the right operand to 0"
    file_lang: str = ""
    target_line: int = 0
    expected: str = ""          # the concrete value the fix must produce, if known
    context: str = ""           # optional source slice


# ---- interfaces ----------------------------------------------------------
class BigModel(Protocol):
    def plan_fixes(self, divergences: List[Finding], intent: Intent) -> List[FixTask]: ...


class SmallModel(Protocol):
    def write_fix(self, task: FixTask, source: str) -> str: ...


# =========================================================================
# MockLLM  — deterministic, no network. Both roles in one object.
# =========================================================================
class MockLLM:
    """Deterministic stand-in that honours the real contract.

    - plan_fixes: turns each divergence into one concrete FixTask.
    - write_fix : for a value divergence with a known `expected`, emits the
      corrected one-liner. It does NOT invent semantics — it only applies the
      value the big model already pinned (that is exactly the 1B's safe job)."""

    def plan_fixes(self, divergences: List[Finding], intent: Intent) -> List[FixTask]:
        tasks: List[FixTask] = []
        for f in divergences:
            if f.verdict == VALUE_DIVERGENCE:
                instr = (f"At line {f.line}, the value is {f.actual!r} but the "
                         f"requirement needs {f.expected!r}. Change it to "
                         f"{f.expected!r} and nothing else.")
                tasks.append(FixTask(finding_id=f.expectation_id, instruction=instr,
                                     file_lang=intent.language, target_line=f.line,
                                     expected=f.expected))
            elif f.verdict == MISSING:
                instr = (f"The required construct {f.note} is absent. Add it so "
                         f"the requirement '{intent.requirement}' holds.")
                tasks.append(FixTask(finding_id=f.expectation_id, instruction=instr,
                                     file_lang=intent.language, target_line=f.line))
        return tasks

    def write_fix(self, task: FixTask, source: str) -> str:
        if task.expected:
            return (f"# fix for {task.finding_id} @ line {task.target_line}\n"
                    f"# apply value: {task.expected}\n{task.expected}")
        return f"# fix for {task.finding_id}: {task.instruction}"


# =========================================================================
# Real clients (optional; need `httpx` and a running local model)
# =========================================================================
_BIG_SYS = (
    "You are the planner. You are given divergences between what the code does "
    "and what it must do. For EACH divergence output one bounded fix-task as "
    "JSON {finding_id, instruction, expected}. Do not write code; write the "
    "smallest precise instruction. `expected` is the exact value the fix must "
    "produce when you know it.")

_SMALL_SYS = (
    "You follow one bounded instruction and output ONLY the corrected code "
    "snippet for that one spot. No prose, no explanation. Apply exactly the "
    "value/instruction given; do not redesign anything.")


class _HTTPBase:
    def __init__(self, model: str, base_url: str, api_key: str = "sk-local",
                 timeout: float = 120.0):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def _chat(self, system: str, user: str, temperature: float = 0.0) -> str:
        import httpx  # optional dependency, imported lazily
        url = f"{self.base_url}/chat/completions"
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "temperature": temperature,
        }
        headers = {"Authorization": f"Bearer {self.api_key}"}
        with httpx.Client(timeout=self.timeout) as client:
            r = client.post(url, json=payload, headers=headers)
            r.raise_for_status()
            return r.json()["choices"][0]["message"]["content"]


class OpenAICompatClient(_HTTPBase):
    """Works against any OpenAI-compatible server: llama.cpp --server, vLLM,
    LM Studio, text-generation-webui, or Ollama's /v1 endpoint.

    Big role: base_url like http://localhost:8000/v1 , a capable model.
    Small role: point at your 1B (e.g. Qwen2.5-Coder-1.5B) the same way."""

    def plan_fixes(self, divergences: List[Finding], intent: Intent) -> List[FixTask]:
        tasks: List[FixTask] = []
        for f in divergences:
            user = json.dumps({
                "requirement": intent.requirement,
                "finding_id": f.expectation_id, "verdict": f.verdict,
                "line": f.line, "expected": f.expected, "actual": f.actual,
                "note": f.note})
            raw = self._chat(_BIG_SYS, user)
            obj = _loose_json(raw) or {}
            tasks.append(FixTask(
                finding_id=obj.get("finding_id", f.expectation_id),
                instruction=obj.get("instruction", raw.strip()),
                file_lang=intent.language, target_line=f.line,
                expected=str(obj.get("expected", f.expected or ""))))
        return tasks

    def write_fix(self, task: FixTask, source: str) -> str:
        user = (f"Language: {task.file_lang}\nInstruction: {task.instruction}\n"
                f"Expected value (if any): {task.expected}\n"
                f"Return only the corrected snippet.")
        return self._chat(_SMALL_SYS, user).strip()


class OllamaClient(OpenAICompatClient):
    """Convenience: Ollama exposes an OpenAI-compatible API at /v1."""
    def __init__(self, model: str = "qwen2.5-coder:1.5b",
                 base_url: str = "http://localhost:11434/v1", **kw):
        super().__init__(model=model, base_url=base_url, **kw)


def _loose_json(text: str) -> Optional[dict]:
    """Best-effort: pull the first {...} block out of a chatty model reply."""
    try:
        return json.loads(text)
    except Exception:
        pass
    i, j = text.find("{"), text.rfind("}")
    if 0 <= i < j:
        try:
            return json.loads(text[i:j + 1])
        except Exception:
            return None
    return None


def make_clients(mode: str = "mock", **kw):
    """(big, small) factory. mode: 'mock' | 'ollama' | 'openai'.

    For openai/ollama you may pass big_model, small_model, big_url, small_url."""
    if mode == "mock":
        m = MockLLM()
        return m, m
    if mode == "ollama":
        big = OllamaClient(model=kw.get("big_model", "qwen2.5-coder:7b"))
        small = OllamaClient(model=kw.get("small_model", "qwen2.5-coder:1.5b"))
        return big, small
    if mode == "openai":
        big = OpenAICompatClient(kw.get("big_model", "big"),
                                 kw.get("big_url", os.environ.get("BIG_URL", "http://localhost:8000/v1")))
        small = OpenAICompatClient(kw.get("small_model", "small"),
                                   kw.get("small_url", os.environ.get("SMALL_URL", "http://localhost:8001/v1")))
        return big, small
    raise ValueError(f"unknown mode {mode!r}")
