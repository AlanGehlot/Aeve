# Aeve Project Rules

## Workspace Branching Policy (Mandatory)

When spawning subagents for **any** of the following task types, you MUST use `Workspace: 'branch'` to create an isolated workspace clone:

- Complex refactors touching more than 3 files
- Exploratory or experimental changes (trying multiple approaches)
- Any task that modifies core architecture files (`aeve_server.py`, `aeve_graph.py`, `skeleton.py`, `orchestrator.py`)
- Benchmark runs that write to exercise solution files
- Any task where failure could corrupt the working directory

### Rationale
Branch workspaces create an isolated copy of the repository. The subagent can freely experiment, break things, or attempt risky changes without polluting the main project directory. If the work succeeds, it gets merged back. If it fails, the branch is thrown away cleanly.

### Example
```
invoke_subagent:
  Workspace: 'branch'    # ← REQUIRED for isolation
  TypeName: 'self'
  Role: 'Refactor Worker'
  Prompt: '...'
```

### Exceptions
Simple, low-risk tasks (reading files, running tests, quick lookups) may use `Workspace: 'inherit'` to avoid the overhead of cloning.

---

## Terminal Command Safety

All terminal commands executed by agents are gated by the Terminal Sandbox hook (`.agents/hooks.json`). The sandbox:

1. **Blocks** destructive commands (rm -rf /, format, fork bombs, remote code execution via curl|sh, registry manipulation, shutdown)
2. **Auto-allows** safe commands (pytest, cat, ls, mkdir, git status/log/diff, pip list/show)
3. **Prompts the user** for anything unrecognized or commands that reference paths outside `D:\Aeve`

Agents should NOT attempt to bypass or disable the sandbox.

---

## General Guidelines

- Always clean up temporary files after benchmark runs (`D:\Aeve\tmp\*`)
- Use `aeve_bridge.py` for AST-aware code editing when available
- Prefer `find_symbol` and `aeve_read` over raw `view_file` for navigating code
- Run `pytest` to validate changes before reporting success
