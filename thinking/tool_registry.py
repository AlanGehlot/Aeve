"""
The single source of truth for what a tool IS.

Before this module a tool existed as five independent declarations that had to
agree by hand:

    1. thinking/tools_json/<name>.json      the schema the model is shown
    2. an `elif tool_name == "..."` branch  what actually runs
    3. an entry in BUILTIN_TOOL_NAMES       what "did you mean" knows about
    4. membership in MUTATING_TOOLS /       whether the phase filter lets it
       READ_TOOLS / PARALLEL_SAFE_TOOLS     run, and whether it may be forked
    5. a mention in prompts_json/tools.json what the model is told to do

Nothing bound them, and they had already diverged: `multi_edit`,
`restore_checkpoint` and `list_checkpoints` were advertised to the model and
recommended in the system prompt while falling through to "unknown tool", and
`mcp_tool_search` ran without ever being advertised. The model was being told,
in bold, NOT to chain single edits for coordinated changes and to reach for
`restore_checkpoint` on undo - the two highest-stakes operations it has - and
both instructions led to an error string.

Now there is one declaration. `@register(...)` in executor.py binds the name,
the handler and the capability flags together, and the schema is read from the
JSON file of the same name. Everything else is DERIVED:

  * the advertised tool list is filtered to names that have a handler, so it is
    not possible to offer the model a tool that cannot run
  * the capability sets (mutating / read-only / parallel-safe / research) are
    computed from the flags on the declaration
  * `verify()` reports any JSON file with no handler and any handler with no
    JSON, which is the check `tool_schema` has described in a comment since the
    beginning and never had

The registry is populated as a side effect of importing `thinking.executor`.
Accessors call `_ensure_loaded()` first, so a caller never has to know that.
That import is deferred rather than top-level because executor imports this
module; keeping the edge one-directional at module scope is what stops the
cycle.
"""
from __future__ import annotations

import glob as _glob
import json
import os
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set

from memory.logger import get_logger

logger = get_logger(__name__)

TOOLS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools_json")

#: Extras a handler can ask the dispatcher for, beyond `args`. Declared per
#: tool rather than sniffed from the signature: an inspection-based dispatcher
#: silently changes behaviour when someone renames a parameter, and this is the
#: one table in the codebase where a silent change is least affordable.
#: These are the literal KEYWORD ARGUMENT NAMES the dispatcher will pass, so a
#: handler declaring a need must accept a parameter of exactly that name.
NEEDS_ASK_USER = "ask_user_callback"
NEEDS_READ_ONLY = "read_only"
NEEDS_MCP = "mcp_manager"
_VALID_NEEDS = {NEEDS_ASK_USER, NEEDS_READ_ONLY, NEEDS_MCP}


@dataclass
class Tool:
    """One tool: its name, what runs it, and what it is allowed to do."""
    name: str
    handler: Callable[..., Any]

    #: Changes something on disk or in the outside world. Refused outright in
    #: a read-only phase - not merely left out of the advertised list, which is
    #: a guarantee by omission and therefore not a guarantee.
    mutating: bool = False

    #: Safe to run CONCURRENTLY with other calls in the same turn: a pure read,
    #: no file writes, no process side effects, no user interaction, no
    #: ordering dependency. Stricter than "not mutating" on purpose -
    #: `ask_user` is interactive and `bash_kill` mutates process state.
    parallel_safe: bool = False

    #: Offered during the research phase. Defaults to "not mutating", which is
    #: right for everything except the shell tools, where `bash` is allowed
    #: (with the command policy in read-only mode) and `bash_background` is not
    #: - a persistent background process is a side effect, and advertising a
    #: tool that always errors only spends tokens.
    research: Optional[bool] = None

    #: Belongs to the research phase only, even though it is read-only. Every
    #: tool is re-serialised into EVERY request of a phase, so an unusable one
    #: is a fixed per-step tax: by the time execution runs, memory retrieval has
    #: already happened and advertising it again costs ~350 tokens a call.
    research_only: bool = False

    #: Offered only when sub-agents are enabled.
    needs_subagents: bool = False

    #: Schema is generated at request time rather than read from a JSON file -
    #: `mcp_tool_search` lists the currently-available MCP tools in its own
    #: description, so it cannot be static. Excluded from the JSON checks and
    #: from `schemas()`; whoever generates it is responsible for offering it.
    dynamic_schema: bool = False

    #: Extras the handler wants passed as keyword arguments.
    needs: frozenset = field(default_factory=frozenset)

    #: Populated from tools_json/<name>.json on first access.
    _schema: Optional[Dict[str, Any]] = None
    _schema_loaded: bool = False

    def __post_init__(self):
        bad = set(self.needs) - _VALID_NEEDS
        if bad:
            raise ValueError(f"tool {self.name!r} declares unknown needs {sorted(bad)}; "
                             f"valid: {sorted(_VALID_NEEDS)}")
        if self.research is None:
            self.research = not self.mutating
        if self.parallel_safe and self.mutating:
            raise ValueError(f"tool {self.name!r} cannot be both mutating and "
                             f"parallel_safe - concurrent writes have no defined order")
        try:
            import inspect
            params = inspect.signature(self.handler).parameters
            if not any(p.kind is inspect.Parameter.VAR_KEYWORD
                       for p in params.values()):
                missing = sorted(set(self.needs) - set(params))
                if missing:
                    raise ValueError(
                        f"tool {self.name!r} declares needs {missing} but its "
                        f"handler {self.handler.__name__}{inspect.signature(self.handler)} "
                        f"has no such parameter")
        except (TypeError, ValueError) as e:
            if isinstance(e, ValueError):
                raise

    def set_schema(self, schema: Dict[str, Any]):
        """Programmatically inject a schema (e.g. for plugins)."""
        self._schema = schema
        self._schema_loaded = True

    @property
    def schema(self) -> Optional[Dict[str, Any]]:
        if not self._schema_loaded:
            self._schema_loaded = True
            path = os.path.join(TOOLS_DIR, f"{self.name}.json")
            try:
                with open(path, encoding="utf-8") as f:
                    self._schema = json.load(f)
            except FileNotFoundError:
                if not self.dynamic_schema:
                    logger.warning(f"missing schema file: {path}")
                self._schema = None
            except (OSError, json.JSONDecodeError) as e:
                logger.error(f"Tool schema {self.name}.json is unreadable: {e}")
                self._schema = None
        return self._schema


_REGISTRY: Dict[str, Tool] = {}
_LOADED = False


def register(name: str, *, mutating: bool = False, parallel_safe: bool = False,
             research: Optional[bool] = None, research_only: bool = False,
             needs_subagents: bool = False, dynamic_schema: bool = False,
             needs: tuple = ()):
    """Bind a handler to a tool name and its capabilities.

    Used as a decorator in executor.py. Returns the handler unchanged, so the
    function stays directly callable and testable.
    """
    def _decorate(fn):
        if name in _REGISTRY:
            raise ValueError(
                f"tool {name!r} is already registered by "
                f"{getattr(_REGISTRY[name].handler, '__name__', '?')}")
        _REGISTRY[name] = Tool(name=name, handler=fn, mutating=mutating,
                               parallel_safe=parallel_safe, research=research,
                               research_only=research_only,
                               needs_subagents=needs_subagents,
                               dynamic_schema=dynamic_schema,
                               needs=frozenset(needs))
        return fn
    return _decorate


def _ensure_loaded() -> None:
    """Import executor once so its @register decorators have run."""
    global _LOADED
    if _LOADED:
        return
    _LOADED = True                       # set first: executor imports us back
    import thinking.executor            # noqa: F401  (registration side effect)


# --------------------------------------------------------------------------- #
# Derived views. Nothing below is maintained by hand.
# --------------------------------------------------------------------------- #

def get(name: str) -> Optional[Tool]:
    _ensure_loaded()
    return _REGISTRY.get(name)


def all_tools() -> Dict[str, Tool]:
    _ensure_loaded()
    return dict(_REGISTRY)


def names() -> List[str]:
    _ensure_loaded()
    return sorted(_REGISTRY)


def mutating_tools() -> Set[str]:
    _ensure_loaded()
    return {n for n, t in _REGISTRY.items() if t.mutating}


def read_tools() -> Set[str]:
    _ensure_loaded()
    return {n for n, t in _REGISTRY.items() if not t.mutating}


def parallel_safe_tools() -> Set[str]:
    _ensure_loaded()
    return {n for n, t in _REGISTRY.items() if t.parallel_safe}


def research_tools() -> Set[str]:
    _ensure_loaded()
    return {n for n, t in _REGISTRY.items() if t.research}


def research_only_tools() -> Set[str]:
    _ensure_loaded()
    return {n for n, t in _REGISTRY.items() if t.research_only}


def subagent_tools() -> Set[str]:
    _ensure_loaded()
    return {n for n, t in _REGISTRY.items() if t.needs_subagents}


def allowed_for_phase(phase: str, allow_sub_agents: bool = False) -> Set[str]:
    """Names permitted in `phase`. Derived, never hand-maintained.

    Research is allow-listed (read-only tools plus `bash`, whose command policy
    is put into read-only mode); execution permits everything except the
    research-only retrieval tools. Sub-agent tools are gated on top of both.
    """
    _ensure_loaded()
    out = set()
    for name, t in _REGISTRY.items():
        if t.needs_subagents and not allow_sub_agents:
            continue
        if phase == "research":
            if t.mutating or not t.research:
                continue
        elif t.research_only:
            continue
        out.add(name)
    return out


def schemas(phase: Optional[str] = None) -> List[Dict[str, Any]]:
    """Every tool schema that has BOTH a handler and a JSON file.

    This is the list the model is offered, and the filter is the point: a tool
    with no handler is never advertised, so the class of bug where the prompt
    recommends a tool that returns "unknown tool" cannot recur. Orphans are
    reported by verify(), not silently dropped into the void.
    """
    _ensure_loaded()
    out = []
    for name in sorted(_REGISTRY):
        tool = _REGISTRY[name]
        if tool.dynamic_schema or tool.schema is None:
            continue
        if phase == "research" and not tool.research:
            continue
        out.append(tool.schema)
    return out


# --------------------------------------------------------------------------- #
# The invariant
# --------------------------------------------------------------------------- #

def verify() -> List[str]:
    """
    Problems that used to be discoverable only by watching the model fail.

    Returns a list of human-readable problems; empty means the registry, the
    JSON directory and the dispatcher agree. `tests/test_tool_registry.py`
    asserts it is empty. Callers in production log it rather than raising: a
    stray JSON file should not stop the app from starting, it should be loud.
    """
    _ensure_loaded()
    problems: List[str] = []

    on_disk = {os.path.splitext(os.path.basename(p))[0]
               for p in _glob.glob(os.path.join(TOOLS_DIR, "*.json"))}
    registered = {n for n, t in _REGISTRY.items() if not t.dynamic_schema}

    for orphan in sorted(on_disk - registered):
        problems.append(
            f"tools_json/{orphan}.json declares a tool with no handler. It is "
            f"NOT advertised to the model, so nothing is broken at runtime - "
            f"either implement it with @register({orphan!r}, ...) or delete "
            f"the file.")

    for undeclared in sorted(registered - on_disk):
        problems.append(
            f"tool {undeclared!r} has a handler but no tools_json/"
            f"{undeclared}.json, so the model is never offered it. Add the "
            f"schema, or drop the @register if it is dispatcher-internal.")

    for name in sorted(registered & on_disk):
        schema = _REGISTRY[name].schema or {}
        if schema.get("name") != name:
            problems.append(
                f"tools_json/{name}.json declares name={schema.get('name')!r}, "
                f"which is what the provider will send back - it must match "
                f"the file and the @register name.")
        params = schema.get("parameters") or {}
        props = params.get("properties") or {}
        for required in (params.get("required") or []):
            if required not in props:
                problems.append(
                    f"tools_json/{name}.json lists {required!r} as required but "
                    f"does not declare it in properties {sorted(props)}. "
                    f"Providers reject the whole request for this, with an "
                    f"error that names an index rather than a tool.")
    return problems


def log_verification() -> None:
    """Report registry problems at import time. Never raises."""
    try:
        for problem in verify():
            logger.error(f"Tool registry: {problem}")
    except Exception as e:                          # pragma: no cover
        logger.debug(f"Tool registry verification skipped: {e}")
