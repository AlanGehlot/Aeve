"""
On-demand loading of MCP tool schemas.

**The cost.** Every tool advertised to the model is re-serialised into the
request on EVERY ReAct step. A built-in like `grep` is worth that: it gets used.
An MCP server's toolset usually is not — a Postgres server ships ~8 tools, a
GitHub server ~40, and a run that touches none of them still pays for all of
them at every one of its 20-50 steps. Three mid-size servers is comfortably
10-20k tokens of fixed prefix per call, which on Gemini Flash input pricing is
real money and, worse, is *cumulative*: it is charged again for each step.

**The fix.** Advertise a catalog instead of the schemas. The model sees one
small meta-tool, `mcp_tool_search`, whose description lists every MCP tool by
name and one-line summary (~15 tokens each instead of ~200). When the model
decides it needs one, it searches, the matching tools are *activated*, and from
the next step onward their real schemas are in the tools array like any other
tool. Nothing is lost — only the schemas of tools this run never touches.

Three properties worth stating, because they are what make this safe:

- **Activation is monotonic.** A tool is never un-advertised mid-run, so the
  tools array only ever grows. This matters for prompt caching: the array is
  part of the cached prefix, so each activation costs one cache miss. Monotonic
  growth means at most one miss per distinct search, not one per step.
- **Direct calls still work.** If a model names an MCP tool it was never shown
  (it saw the name in the catalog and guessed the arguments), the executor still
  routes it to the server and activates it, rather than dead-ending. The catalog
  is a hint, not a gate.
- **It only engages when it pays.** With one small server the catalog costs more
  than it saves, so `auto` mode inlines everything below a threshold and defers
  only above it. Deferral is not free — it spends one extra ReAct step on the
  search — and a run that would have used the tools anyway is slightly worse off.
  The threshold is where "usually wasted" beats "one extra step".
"""
from __future__ import annotations

import json
import logging
from typing import Any, Dict, Iterable, List, Optional, Set

logger = logging.getLogger(__name__)

#: Name of the meta-tool. Deliberately not prefixed like an MCP tool so it can
#: never collide with one, and listed in tool_schema.READ_TOOLS so the phase
#: filter treats it as the read-only lookup it is.
SEARCH_TOOL_NAME = "mcp_tool_search"

#: `auto` defers only above the thresholds; `always` defers whenever any MCP
#: tool exists; `never` restores the old inline-everything behaviour.
MODES = ("auto", "always", "never")

#: Below BOTH of these, inlining is cheaper than the catalog + the extra step.
DEFAULT_MIN_TOOLS = 6
DEFAULT_MIN_TOKENS = 1200

#: Summary length in the catalog. Long enough to disambiguate two tools on the
#: same server, short enough that 50 tools cost ~1k tokens rather than ~10k.
_SUMMARY_CHARS = 96

#: Cap on how many tools one search may activate. A greedy query ("tool") would
#: otherwise re-inline the whole toolset and undo the saving.
_MAX_ACTIVATE = 5

#: Words that carry no signal in a tool query. Without this, "open a pull
#: request on github" matched every tool whose description says "GitHub" —
#: seven of them — and re-inlined most of what deferral had just saved.
_STOPWORDS = {
    "the", "and", "for", "with", "from", "into", "that", "this", "there",
    "use", "using", "used", "call", "tool", "tools", "mcp", "server", "please",
    "need", "want", "get", "can", "will", "should", "would", "some", "any",
    "all", "new", "via", "about", "out", "its", "it's", "you", "your", "our",
}



def estimate_tokens(obj: Any) -> int:
    """Rough token count of a serialised schema (~4 chars/token)."""
    try:
        return len(json.dumps(obj, ensure_ascii=False)) // 4
    except (TypeError, ValueError):
        return len(str(obj)) // 4


def _name_of(tool: Dict[str, Any]) -> str:
    if not isinstance(tool, dict):
        return ""
    if isinstance(tool.get("function"), dict):
        return tool["function"].get("name") or ""
    return tool.get("name") or ""


def _description_of(tool: Dict[str, Any]) -> str:
    if isinstance(tool.get("function"), dict):
        return tool["function"].get("description") or ""
    return tool.get("description") or ""


def _summarise(text: str, limit: int = _SUMMARY_CHARS) -> str:
    """First sentence-ish of a description, collapsed to one line."""
    one_line = " ".join((text or "").split())
    if not one_line:
        return "(no description)"
    cut = one_line.find(". ")
    if 0 < cut <= limit:
        one_line = one_line[:cut]
    if len(one_line) > limit:
        one_line = one_line[:limit - 1].rstrip() + "…"
    return one_line


class DeferredMCPTools:
    """The activation state for one run.

    Constructed per phase from the MCP tool list. `apply()` rewrites an already
    phase-filtered, OpenAI-shaped tool list into the deferred form; `activate()`
    and `search()` move tools from the catalog into that list.
    """

    def __init__(self, tools: Iterable[Dict[str, Any]],
                 mode: str = "auto",
                 min_tools: int = DEFAULT_MIN_TOOLS,
                 min_tokens: int = DEFAULT_MIN_TOKENS,
                 servers: Optional[Dict[str, str]] = None):
        self.mode = mode if mode in MODES else "auto"
        self.min_tools = max(0, int(min_tools))
        self.min_tokens = max(0, int(min_tokens))
        self.servers = dict(servers or {})
        self.by_name: Dict[str, Dict[str, Any]] = {}
        for t in tools or []:
            name = _name_of(t)
            if name:
                self.by_name[name] = t
        self.activated: Set[str] = set()
        #: True once `apply()` has actually put the catalog into a tools array.
        #: The research phase filters MCP tools out entirely, so the catalog is
        #: never offered there — and the executor must not suggest a tool the
        #: current phase cannot call.
        self.engaged = False
        self._dirty = False
        self.full_tokens = sum(estimate_tokens(t) for t in self.by_name.values())

    # ---------------------------------------------------------------- state --
    @property
    def deferred(self) -> bool:
        """Whether this run hides schemas behind the catalog."""
        if self.mode == "never" or not self.by_name:
            return False
        if self.mode == "always":
            return True
        return (len(self.by_name) >= self.min_tools
                or self.full_tokens >= self.min_tokens)

    @property
    def names(self) -> Set[str]:
        return set(self.by_name)

    def consume_dirty(self) -> bool:
        """True once after each change, so a caller can rebuild its tools array."""
        was, self._dirty = self._dirty, False
        return was

    def activate(self, names: Iterable[str]) -> List[str]:
        """Make named tools visible from the next step. Returns what changed."""
        added = [n for n in names if n in self.by_name and n not in self.activated]
        if added:
            self.activated.update(added)
            self._dirty = True
            logger.info(f"[MCP] activated tool schemas: {', '.join(sorted(added))}")
        return added

    # ------------------------------------------------------------- catalogue --
    def catalog_lines(self) -> List[str]:
        rows = []
        for name in sorted(self.by_name):
            server = self.servers.get(name)
            label = f"{name} [{server}]" if server else name
            rows.append(f"- {label}: {_summarise(_description_of(self.by_name[name]))}")
        return rows

    def search_tool_schema(self) -> Dict[str, Any]:
        """The single tool that stands in for every deferred schema.

        The catalog lives in the description rather than in a tool result on
        purpose: the tools array is part of the cached prompt prefix, while a
        tool result is transcript that is re-sent, uncached, for the rest of the
        run.
        """
        catalog = "\n".join(self.catalog_lines())
        pending = sorted(self.by_name.keys() - self.activated)
        description = (
            "Load the full parameter schema for one or more MCP tools so you can "
            "call them. Their schemas are not loaded by default — only the names "
            "and summaries below are. Call this with a query describing what you "
            "need; the matching tools become directly callable on the NEXT step. "
            "Do not call this for built-in tools (read, grep, aeve_edit, bash, …) "
            "— those are always available.\n\n"
            f"Available MCP tools ({len(pending)} not yet loaded):\n{catalog}"
        )
        return {
            "type": "function",
            "function": {
                "name": SEARCH_TOOL_NAME,
                "description": description,
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": (
                                "What you need the tool for, or an exact tool name "
                                "from the list above. Multiple names may be given "
                                "separated by commas."),
                        },
                    },
                    "required": ["query"],
                },
            },
        }

    # ---------------------------------------------------------------- search --
    def search(self, query: str, limit: int = _MAX_ACTIVATE) -> str:
        """Match, activate, and report back. Deliberately terse.

        The report does NOT include the schemas. They arrive in the next
        request's tools array, where the provider caches them; repeating them
        here would put a second copy in the transcript, re-sent every subsequent
        step — the exact cost this module exists to remove.
        """
        q = (query or "").strip()
        if not q:
            return ("Error: `query` is required. Give a tool name from the "
                    "catalog, or a phrase describing what you need.")

        terms = [t for t in (p.strip().lower() for p in q.replace(",", " ").split())
                 if len(t) > 2 and t not in _STOPWORDS]
        if not terms:
            return (f"'{q}' is too vague to match a tool. Name a tool from the "
                    f"catalog, or describe the operation (e.g. 'create issue').")

        by_name_hit, by_desc_hit = [], []
        for name, tool in self.by_name.items():
            hay_name = name.lower()
            hay_desc = _description_of(tool).lower()
            name_score = sum(20 if t == hay_name else 6 if t in hay_name else 0
                             for t in terms)
            desc_score = sum(2 for t in terms if t in hay_desc)
            if name_score:
                by_name_hit.append((name_score + desc_score, name))
            elif desc_score:
                by_desc_hit.append((desc_score, name))

        # A name match is a much stronger signal than a description match, so a
        # single name hit suppresses the description-only long tail entirely.
        # Otherwise "github" in eight descriptions outvotes "pull_request" in
        # the one tool that is actually wanted.
        scored = by_name_hit or by_desc_hit
        if not scored:
            return (f"No MCP tool matched '{q}'. Available: "
                    f"{', '.join(sorted(self.by_name)) or '(none)'}. "
                    f"If none of these fit, use the built-in tools instead.")

        scored.sort(key=lambda s: (-s[0], s[1]))
        # Keep only what is close to the best match. A flat top-N would happily
        # load four weak matches alongside one obvious answer.
        best = scored[0][0]
        scored = [s for s in scored if s[0] >= best * 0.6]
        picked = [n for _, n in scored[:max(1, limit)]]
        newly = self.activate(picked)
        already = [n for n in picked if n not in newly]

        lines = [f"Loaded {len(picked)} MCP tool schema(s); they are callable "
                 f"from your next step:"]
        for n in picked:
            server = self.servers.get(n)
            lines.append(f"- {n}{f' [{server}]' if server else ''}: "
                         f"{_summarise(_description_of(self.by_name[n]), 140)}")
        if already:
            lines.append(f"(already loaded: {', '.join(already)})")
        if len(scored) > len(picked):
            lines.append(f"{len(scored) - len(picked)} weaker match(es) were not "
                         f"loaded; search again with a more specific name if needed.")
        return "\n".join(lines)


def build_tools(mcp_manager: Any, config: Any, phase: str,
                allow_sub_agents: bool, model: str,
                static_fallback: Iterable[Dict[str, Any]] = (),
                registry: Optional[DeferredMCPTools] = None):
    """Assemble the tools array for one phase, deferring MCP schemas if it pays.

    Returns `(tools_for_provider, registry)`. Pass the returned registry back in
    on later steps of the same phase: it carries the activation set, and it is
    also what tells the executor which schemas exist. A fresh registry per phase
    means one run's activations do not leak into the next.
    """
    from thinking.tool_schema import (select as _select, for_provider as _for_provider,
                                      load_tools as _load_tools)

    declared = _load_tools() or list(static_fallback)
    mcp_tools: List[Dict[str, Any]] = []
    if mcp_manager is not None:
        try:
            mcp_tools = list(mcp_manager.get_dynamic_tools() or [])
        except Exception as e:                       # a broken server must not kill the run
            logger.error(f"[MCP] tool discovery failed, continuing without it: {e}")

    if registry is None:
        registry = DeferredMCPTools(
            mcp_tools,
            mode=str(getattr(config, "mcp_defer_schemas", "auto") or "auto"),
            min_tools=int(getattr(config, "mcp_defer_min_tools", DEFAULT_MIN_TOOLS)),
            min_tokens=int(getattr(config, "mcp_defer_min_tokens", DEFAULT_MIN_TOKENS)),
            servers=dict(getattr(mcp_manager, "tool_servers", {}) or {}),
        )
        if mcp_manager is not None:
            mcp_manager.deferral = registry

    selected = _select(declared + mcp_tools, phase=phase,
                       allow_sub_agents=allow_sub_agents)
    selected = apply(selected, registry)
    return _for_provider(selected, model), registry


def apply(selected: List[Dict[str, Any]],
          registry: Optional[DeferredMCPTools]) -> List[Dict[str, Any]]:
    """Rewrite a phase-filtered tool list into its deferred form.

    Runs AFTER `tool_schema.select()` so it never re-admits a tool the phase
    filter removed — in the research phase MCP tools are already gone, and this
    correctly becomes a no-op there rather than smuggling a catalog back in.
    """
    if not registry or not registry.deferred:
        return selected
    mcp_names = registry.names
    present = [t for t in selected if _name_of(t) in mcp_names]
    if not present:
        return selected                      # phase filtered them all out
    hidden = [t for t in present if _name_of(t) not in registry.activated]
    if not hidden:
        return selected                      # everything is loaded; no catalog needed
    kept = [t for t in selected
            if _name_of(t) not in mcp_names or _name_of(t) in registry.activated]
    logger.info(f"[MCP] deferring {len(hidden)} tool schema(s) "
                f"(~{sum(estimate_tokens(t) for t in hidden)} tokens/step) behind "
                f"{SEARCH_TOOL_NAME}")
    kept.append(registry.search_tool_schema())
    registry.engaged = True
    return kept
