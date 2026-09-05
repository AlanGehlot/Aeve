"""
Tool schema normalisation and per-phase tool policy.

Two problems this fixes.

**Format.** Every tool in tools.py is written in Anthropic's shape
(`{"name", "description", "input_schema"}`) and handed straight to
`litellm.acompletion(tools=...)`, which takes OpenAI's shape
(`{"type": "function", "function": {"name", "description", "parameters"}}`).
The response is then read back as OpenAI (`tool_call.function.name`). LiteLLM's
Anthropic path is forgiving about this; its Gemini and OpenAI paths are not, and
the configured default model is Gemini. Normalising at the call site keeps one
canonical format and lets LiteLLM translate per provider.

**Phase.** The research prompt says "DO NOT make any code modifications during
this phase" and then the loop passes the full toolset, including `patch` and
`aeve_edit`. The only filter anywhere is on `agent`. A phase boundary enforced
by one sentence of English is not a phase boundary; here it is a list.
"""
from __future__ import annotations

import glob as _glob
import json
import os
from typing import Any, Dict, Iterable, List, Optional, Set

import logging

from thinking import tool_registry as registry

logger = logging.getLogger(__name__)

TOOLS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools_json")

RESEARCH = "research"
EXECUTION = "execution"

# The capability sets are DERIVED from the tool registry (thinking/tool_registry),
# the single source of truth: each @register(...) in executor.py declares
# mutating / parallel_safe / research / research_only, and everything below reads
# straight off it. There is no second hand-maintained list left to drift from the
# dispatcher — the bug class where a tool was advertised-but-unrunnable, or
# mutating-but-not-refused-in-research, cannot recur. Kept as an accessor under
# the old name so the orchestrators' call sites (PARALLEL_SAFE_TOOLS()) are
# unchanged.
def PARALLEL_SAFE_TOOLS() -> Set[str]:
    """Names safe to run CONCURRENTLY in one turn: a pure read, no file writes, no
    process side effects, no user interaction, no ordering dependency. Stricter
    than "not mutating" — `ask_user` is interactive and `bash_kill` mutates
    process state. Derived from the registry's parallel_safe flags."""
    return registry.parallel_safe_tools()

#: bash is allowed while researching, but the command policy is put into
#: read-only mode so anything that writes needs approval
SHELL_TOOLS: Set[str] = {"bash", "bash_background"}

#: shell tools the RESEARCH phase may use. bash_background is excluded: a
#: persistent background process is a side effect, and the executor refuses it
#: in read-only mode anyway, so advertising it there only wastes tokens on a
#: tool that always errors.
RESEARCH_SHELL_TOOLS: Set[str] = {"bash"}


def tool_name(tool: Dict[str, Any]) -> Optional[str]:
    """Name of a tool in either schema shape."""
    if not isinstance(tool, dict):
        return None
    if "name" in tool:
        return tool["name"]
    fn = tool.get("function")
    if isinstance(fn, dict):
        return fn.get("name")
    return None


def to_openai(tool: Dict[str, Any]) -> Dict[str, Any]:
    """Anthropic-shaped or already-OpenAI-shaped -> OpenAI shape."""
    if tool.get("type") == "function" and isinstance(tool.get("function"), dict):
        return tool                                   # already normalised
    params = (tool.get("input_schema")
              or tool.get("parameters")
              or {"type": "object", "properties": {}})
    return {
        "type": "function",
        "function": {
            "name": tool.get("name", ""),
            "description": tool.get("description", ""),
            "parameters": params,
        },
    }


def normalise(tools: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out, seen = [], set()
    for t in tools or []:
        name = tool_name(t)
        if not name or name in seen:
            continue                                  # a duplicate name breaks dispatch
        seen.add(name)
        out.append(to_openai(t))
    return out


def allowed_for_phase(phase: str, allow_sub_agents: bool = False) -> Optional[Set[str]]:
    """Names permitted in this phase. None means no restriction — execution offers
    everything, MCP tools included. Research is the registry's research set:
    read-only tools plus `bash` (its command policy forced read-only), with
    `agent` gated on sub-agents. Derived from the registry, never hand-maintained.
    (`research_only` tools like the memory readers ARE offered in research; the
    flag only withholds them from execution, which `select` handles below.)"""
    if phase == RESEARCH:
        return registry.allowed_for_phase(RESEARCH, allow_sub_agents)
    return None


def select(tools: Iterable[Dict[str, Any]], phase: str = EXECUTION,
           allow_sub_agents: bool = False,
           extra_allowed: Optional[Set[str]] = None) -> List[Dict[str, Any]]:
    """
    Filter by phase, then normalise.

    MCP tools are treated as read-only for research: their side effects are
    unknown to us, and an unknown side effect is not something to hand a phase
    that is supposed to be looking, not touching. They are all available during
    execution.
    """
    allowed = allowed_for_phase(phase, allow_sub_agents)
    mutating = registry.mutating_tools()
    research_only = registry.research_only_tools()
    picked = []
    for t in tools or []:
        name = tool_name(t)
        if not name:
            continue
        if not allow_sub_agents and name == "agent":
            continue
        if phase == EXECUTION and name in research_only:
            continue
        if allowed is not None:
            if name in mutating:
                continue
            if name not in allowed and not (extra_allowed and name in extra_allowed):
                continue
        picked.append(t)
    return normalise(picked)


def describe_selection(tools: List[Dict[str, Any]]) -> str:
    return ", ".join(sorted(tool_name(t) or "?" for t in tools)) or "(none)"


# --------------------------------------------------------------------------- #
# Loading tools from JSON
#
# Tool definitions live in tools_json/<name>.json as plain data. Adding or
# editing a tool no longer means touching Python, and the same files can be
# read by a UI, a docs page, or a test that checks the executor implements
# every declared tool.
# --------------------------------------------------------------------------- #

_CACHE: Optional[List[Dict[str, Any]]] = None


def validate_tool(doc: Dict[str, Any], source: str = "") -> List[str]:
    """
    Structural problems that providers report as an opaque 400, checked here
    where the file name is still known.

    The one that cost real debugging time: grep.json declared its property as
    `regex_query` but listed `pattern` in `required`, and Gemini answered with
    `function_declarations[11].parameters.required[0]: property is not defined`
    - an index into a filtered, provider-shaped list, with no tool name in it.
    Worse, the same mismatch meant the executor read an argument the model was
    never asked for, so grep silently searched for the empty string and
    truthfully reported "no matches".
    """
    problems = []
    name = doc.get("name") or "(unnamed)"
    where = f"{source or name}"
    params = doc.get("parameters") or {}
    props = params.get("properties") or {}
    if not isinstance(props, dict):
        return [f"{where}: 'properties' is not an object"]
    for r in (params.get("required") or []):
        if r not in props:
            problems.append(
                f"{where}: required lists '{r}', which is not declared in "
                f"properties ({sorted(props)}). Providers reject the whole "
                f"request for this, and the executor will never receive it.")
    return problems


def load_tools(directory: str = TOOLS_DIR, refresh: bool = False) -> List[Dict[str, Any]]:
    global _CACHE
    if _CACHE is not None and not refresh:
        return _CACHE
    # JSON is the authoring format, but it is not by itself an executable
    # capability.  Only expose schemas whose handler is registered.  This keeps
    # an unfinished tool from being offered to a model merely because its schema
    # file landed first; MCP tools are added separately by the orchestrator.
    runnable = set(registry.names())
    tools = []
    for path in sorted(_glob.glob(os.path.join(directory, "*.json"))):
        try:
            with open(path, encoding="utf-8") as f:
                doc = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            logger.error(f"Tool file {os.path.basename(path)} is unreadable and "
                         f"will be skipped: {e}")
            continue
        if not doc.get("name"):
            continue
        if doc["name"] not in runnable:
            logger.warning("Tool schema %s has no registered handler; not exposing it",
                           os.path.basename(path))
            continue
        for problem in validate_tool(doc, os.path.basename(path)):
            logger.error(f"Invalid tool schema — {problem}")
        tools.append(doc)
    _CACHE = tools
    return tools


# --------------------------------------------------------------------------- #
# Provider adaptation
#
# The four providers do not agree on tool shape or on which slice of JSON
# Schema they accept, and the disagreements are silent: Gemini rejects an
# unknown keyword outright, so a schema that works on OpenAI can 400 on Gemini
# with no obvious cause.
# --------------------------------------------------------------------------- #

OPENAI, ANTHROPIC, GEMINI = "openai", "anthropic", "gemini"

#: keys Gemini's function-calling schema (an OpenAPI subset) does not accept
_GEMINI_STRIP = {
    "additionalProperties", "$schema", "$id", "$ref", "definitions", "$defs",
    "examples", "default", "const", "oneOf", "anyOf", "allOf", "not",
    "patternProperties", "minimum", "maximum", "exclusiveMinimum",
    "exclusiveMaximum", "multipleOf", "minLength", "maxLength", "pattern",
    "minItems", "maxItems", "uniqueItems",
}


def provider_of(model: str) -> str:
    """Wire format a model string wants. Defaults to OpenAI, which most follow."""
    m = (model or "").lower()
    if "claude" in m or m.startswith("anthropic"):
        return ANTHROPIC
    if "gemini" in m or m.startswith(("google", "vertex")):
        return GEMINI
    # deepseek, mistral, groq, together, openrouter and the rest speak OpenAI
    return OPENAI


def _sanitise(schema: Any, strip: Set[str]) -> Any:
    if isinstance(schema, dict):
        out = {}
        for k, v in schema.items():
            if k == "properties" and isinstance(v, dict):
                # Do NOT strip keys that are property names
                out[k] = {pk: _sanitise(pv, strip) for pk, pv in v.items()}
            elif k not in strip:
                out[k] = _sanitise(v, strip)
        return out
    if isinstance(schema, list):
        return [_sanitise(v, strip) for v in schema]
    return schema


def to_anthropic(tool: Dict[str, Any]) -> Dict[str, Any]:
    o = to_openai(tool)["function"]
    return {"name": o["name"], "description": o["description"],
            "input_schema": o["parameters"]}


def to_gemini(tool: Dict[str, Any]) -> Dict[str, Any]:
    o = to_openai(tool)
    fn = dict(o["function"])
    fn["parameters"] = _sanitise(fn.get("parameters", {}), _GEMINI_STRIP)
    # Gemini rejects an empty properties object; give it a real, ignorable field
    params = fn["parameters"]
    if params.get("type") == "object" and not params.get("properties"):
        params["properties"] = {"_": {"type": "string",
                                      "description": "unused"}}
    return {"type": "function", "function": fn}


def sanitize_tool_for_all_providers(tool: dict) -> dict:
    """
    Cleans up tool definitions so they pass strict validation on
    Gemini, OpenAI, Anthropic, and local LLMs.
    """
    # 1. Locate the parameters dict depending on format
    if "function" in tool:
        params = tool["function"].get("parameters", {})
    elif "input_schema" in tool:
        params = tool.get("input_schema", {})
    else:
        params = tool.get("parameters", {})

    if not isinstance(params, dict):
        return tool

    props = params.get("properties", {})

    # 2. Fix Gemini Protobuf Crash: Remove required fields that don't exist in properties
    if "required" in params and isinstance(params["required"], list):
        params["required"] = [r for r in params["required"] if r in props]
        if not params["required"]:
            del params["required"]

    # 3. Ensure 'type': 'object' is explicitly defined (required by OpenAI & Gemini)
    if "type" not in params:
        params["type"] = "object"

    # 4. Strip unsupported schema metadata keywords that trigger 400s
    for forbidden_key in ["$schema", "additionalProperties", "default", "title"]:
        params.pop(forbidden_key, None)

    return tool


def for_provider(tools: Iterable[Dict[str, Any]], model: str) -> List[Dict[str, Any]]:
    """Normalise a tool list into the shape the model's provider expects.

    Deep-copied first (O-9): `dict(t)` was a SHALLOW copy, so
    sanitize_tool_for_all_providers mutated the nested `parameters` objects of
    load_tools()'s shared cache in place — after the first request the cache no
    longer matched disk, and stripped keys (required/additionalProperties)
    broke providers that want them, e.g. OpenAI strict mode.
    """
    import copy
    provider = provider_of(model)
    sanitized_tools = [sanitize_tool_for_all_providers(copy.deepcopy(t)) for t in tools]
    
    if provider == ANTHROPIC:
        return [to_anthropic(t) for t in sanitized_tools]
    if provider == GEMINI:
        return [to_gemini(t) for t in sanitized_tools]
    return [to_openai(t) for t in sanitized_tools]


# --------------------------------------------------------------------------- #
# Provider capabilities
#
# Differences worth branching on rather than discovering in production.
# --------------------------------------------------------------------------- #

CAPABILITIES = {
    OPENAI:    {"parallel_tool_calls": True,  "prompt_caching": "automatic",
                "structured_output": True,  "tool_choice": True,
                "system_role": "system"},
    ANTHROPIC: {"parallel_tool_calls": True,  "prompt_caching": "explicit",
                "structured_output": False, "tool_choice": True,
                "system_role": "system"},
    GEMINI:    {"parallel_tool_calls": True,  "prompt_caching": "automatic",
                "structured_output": True,  "tool_choice": True,
                "system_role": "system"},
}


def capabilities(model: str) -> Dict[str, Any]:
    caps = dict(CAPABILITIES[provider_of(model)])
    m = (model or "").lower()
    if "deepseek" in m:
        # DeepSeek speaks the OpenAI wire format but is stricter: it rejects
        # more than one tool call per turn and has no explicit cache control
        caps.update(parallel_tool_calls=False, structured_output=False)
    return caps


def initial_tool_choice(model: str) -> str:
    """Return the safe first-turn tool policy for an agent loop.

    Agent phases are entered only for a code question or a task, so their
    first turn must inspect or act on the workspace.  Leaving this as the
    provider default (``auto``) made Gemini answer a substantial build request
    repeatedly in prose without ever touching the project.  Known provider
    models support the OpenAI-compatible ``required`` value and should be
    held to that contract.

    ``openrouter/openrouter/free`` is a moving router, not a model.  It can
    select a backend without function calling, so forcing the parameter makes
    an otherwise usable request fail with a 400.  Keep it on ``auto`` and let
    the explicit prompt instruction do the best possible job there; users who
    need reliable agent execution should select a named tool-capable model.
    """
    normalized = (model or "").strip().lower()
    if normalized in {"openrouter/openrouter/free", "openrouter/free"}:
        return "auto"
    return "required" if capabilities(model).get("tool_choice") else "auto"
