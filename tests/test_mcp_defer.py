"""
Checks for on-demand MCP tool schema loading (thinking/mcp_defer.py).

Run: python test_mcp_defer.py
"""
import json
import sys

from thinking import mcp_defer
from thinking.mcp_defer import DeferredMCPTools, estimate_tokens


class FakeConfig:
    mcp_defer_schemas = "auto"
    mcp_defer_min_tools = 6
    mcp_defer_min_tokens = 1200
    thinking_model = "gemini/gemini-3-flash"


class FakeMCP:
    """Stands in for MCPClientManager without spawning anything."""
    def __init__(self, tools, servers):
        self._tools, self.tool_servers = tools, servers
        self.tool_map = {t["name"]: object() for t in tools}
        self.deferral = None
        self.calls = 0

    def get_dynamic_tools(self, refresh=False):
        self.calls += 1
        return self._tools


def make_tools():
    """A realistic three-server spread: github, postgres, slack."""
    spec = {
        "github": [
            ("create_issue", "Create a new issue in a GitHub repository."),
            ("list_issues", "List issues in a GitHub repository with filters."),
            ("create_pull_request", "Open a pull request between two branches."),
            ("merge_pull_request", "Merge an open pull request."),
            ("search_code", "Search code across GitHub repositories."),
            ("get_file_contents", "Read the contents of a file in a repository."),
            ("list_commits", "List commits on a branch."),
            ("add_comment", "Comment on an issue or pull request."),
        ],
        "postgres": [
            ("query", "Run a read-only SQL query against the database."),
            ("list_tables", "List tables in the connected schema."),
            ("describe_table", "Show columns and types for a table."),
            ("explain", "Return the query plan for a SQL statement."),
        ],
        "slack": [
            ("post_message", "Post a message to a Slack channel."),
            ("list_channels", "List channels in the workspace."),
            ("read_thread", "Read the replies in a Slack thread."),
        ],
    }
    tools, servers = [], {}
    for server, entries in spec.items():
        for name, desc in entries:
            tools.append({
                "name": name,
                "description": desc + " " + ("Arguments are validated server side "
                                             "and errors are returned verbatim. " * 2),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string", "description": "Repository owner or namespace."},
                        "repo": {"type": "string", "description": "Repository or database name."},
                        "body": {"type": "string", "description": "Free text payload for the call."},
                        "limit": {"type": "integer", "description": "Maximum rows or items to return."},
                    },
                    "required": ["owner"],
                },
            })
            servers[name] = server
    return tools, servers


def main():
    failures = []

    def check(label, cond, detail=""):
        print(f"  {'PASS' if cond else 'FAIL'}  {label}{(' — ' + detail) if detail else ''}")
        if not cond:
            failures.append(label)

    tools, servers = make_tools()
    cfg = FakeConfig()

    print("\n[1] threshold behaviour")
    small = DeferredMCPTools(tools[:3], mode="auto", servers=servers)
    big = DeferredMCPTools(tools, mode="auto", servers=servers)
    check("a tiny toolset stays inline", not small.deferred,
          f"{len(small.by_name)} tools / ~{small.full_tokens} tok")
    check("a real toolset is deferred", big.deferred,
          f"{len(big.by_name)} tools / ~{big.full_tokens} tok")
    check("never mode never defers",
          not DeferredMCPTools(tools, mode="never", servers=servers).deferred)
    check("always mode defers a tiny toolset",
          DeferredMCPTools(tools[:2], mode="always", servers=servers).deferred)
    check("no servers means nothing to defer",
          not DeferredMCPTools([], mode="always").deferred)

    print("\n[2] token cost per step")
    mcp = FakeMCP(tools, servers)
    inline_cfg = FakeConfig()
    inline_cfg.mcp_defer_schemas = "never"
    inline_tools, _ = mcp_defer.build_tools(
        FakeMCP(tools, servers), inline_cfg, "execution", False,
        cfg.thinking_model, static_fallback=[])
    deferred_tools, reg = mcp_defer.build_tools(
        mcp, cfg, "execution", False, cfg.thinking_model, static_fallback=[])
    inline_tok = sum(estimate_tokens(t) for t in inline_tools)
    deferred_tok = sum(estimate_tokens(t) for t in deferred_tools)
    saved = inline_tok - deferred_tok
    print(f"    inline   : {len(inline_tools):2d} tools, ~{inline_tok} tokens/step")
    print(f"    deferred : {len(deferred_tools):2d} tools, ~{deferred_tok} tokens/step")
    print(f"    saved    : ~{saved} tokens/step  ({100*saved//max(1,inline_tok)}%)"
          f"  →  ~{saved*30} tokens over a 30-step run")
    check("deferred form is cheaper", saved > 0)
    check("catalog is one tool", len(deferred_tools) == 1,
          f"{[t['function']['name'] for t in deferred_tools]}")
    check("registry was attached to the manager", mcp.deferral is reg)

    print("\n[3] the catalog still names every tool")
    catalog = deferred_tools[0]["function"]["description"]
    missing = [t["name"] for t in tools if t["name"] not in catalog]
    check("every tool name is discoverable", not missing, str(missing))
    check("server labels are shown", "[github]" in catalog and "[postgres]" in catalog)

    print("\n[4] search activates schemas")
    check("nothing is dirty before a search", not reg.consume_dirty())
    out = reg.search("open a pull request on github")
    print("    search result:\n      " + out.replace("\n", "\n      "))
    check("a relevant tool was activated", "create_pull_request" in reg.activated)
    check("search marks the tools array dirty", reg.consume_dirty())
    check("dirty is consumed once", not reg.consume_dirty())
    check("search reply omits full schemas (they ride in the tools array)",
          "properties" not in out)

    after, _ = mcp_defer.build_tools(mcp, cfg, "execution", False,
                                     cfg.thinking_model, static_fallback=[],
                                     registry=reg)
    names = [t["function"]["name"] for t in after]
    check("activated tool is now directly callable", "create_pull_request" in names)
    check("catalog is still present for the rest", "mcp_tool_search" in names)
    check("unrelated tools stay deferred", "post_message" not in names)
    print(f"    after one search: {len(after)} tools, "
          f"~{sum(estimate_tokens(t) for t in after)} tokens/step")

    print("\n[5] search edge cases")
    check("empty query is an error, not a crash",
          reg.search("").startswith("Error"))
    check("a miss lists the alternatives", "No MCP tool matched" in reg.search("zzzz"))
    check("a greedy query cannot re-inline everything",
          len(DeferredMCPTools(tools, mode="always", servers=servers)
              .search("a e i o u list get create") .splitlines()) <= 12)

    print("\n[6] exact-name lookup")
    reg2 = DeferredMCPTools(tools, mode="always", servers=servers)
    reg2.search("describe_table")
    check("an exact name activates that tool", "describe_table" in reg2.activated)
    check("it does not drag in the whole server", "explain" not in reg2.activated)

    print("\n[7] research phase is untouched")
    research, rreg = mcp_defer.build_tools(
        FakeMCP(tools, servers), cfg, "research", False, cfg.thinking_model,
        static_fallback=[{"name": "read", "description": "Read a file.",
                          "input_schema": {"type": "object", "properties": {}}}])
    rnames = [t["function"]["name"] for t in research]
    check("no MCP catalog leaks into read-only research",
          "mcp_tool_search" not in rnames, str(rnames))
    check("built-in read tools survive", "read" in rnames)
    check("registry is not marked engaged in research", not rreg.engaged)
    check("registry IS marked engaged in execution", reg.engaged)

    print("\n[8] provider shaping still applies")
    anthropic, _ = mcp_defer.build_tools(FakeMCP(tools, servers), cfg, "execution",
                                         False, "claude-sonnet-4", static_fallback=[])
    check("anthropic shape", "input_schema" in anthropic[0] and "name" in anthropic[0])
    gemini, _ = mcp_defer.build_tools(FakeMCP(tools, servers), cfg, "execution",
                                      False, "gemini/gemini-3-flash", static_fallback=[])
    check("gemini shape", gemini[0].get("type") == "function")
    check("gemini schema keeps required", "required" in
          gemini[0]["function"]["parameters"])

    print("\n[9] discovery is cached, not re-spawned per step")
    m = FakeMCP(tools, servers)
    _, r = mcp_defer.build_tools(m, cfg, "execution", False, cfg.thinking_model,
                                 static_fallback=[])
    before = m.calls
    for _ in range(5):
        mcp_defer.build_tools(m, cfg, "execution", False, cfg.thinking_model,
                              static_fallback=[], registry=r)
    check("manager is asked once per rebuild only", m.calls - before == 5,
          "the real manager caches this internally for 5 minutes")

    print("\n" + ("ALL CHECKS PASSED" if not failures
                  else f"{len(failures)} FAILED: {failures}"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
