# Aeve — a coding agent that refuses to guess and lets you undo

Aeve is an AI coding agent with a symbol graph, persistent memory, and an edit
layer whose defining property is verified against the field: **fuzzy matching
with refusal on ambiguity**. Claude Code's Edit tool is exact-match-only;
aider-family tools fuzzy-match and take the first hit. Aeve fuzzy-matches AND
refuses when the target is ambiguous — measured at 0% wrong-function edits on
ambiguous anchors, vs 39% for aider on the same 3,252-trial benchmark.
## What using it feels like

- **State-of-the-art Accuracy.** Achieves a 99.3% pass rate on the Aider-Exercism Python benchmark using Gemini 3.1 Pro (High), significantly outperforming standard search-and-replace architectures. See [BENCHMARK_RESULTS.md](BENCHMARK_RESULTS.md) for full details.
- **Everything is undoable.** A checkpoint is taken automatically at every
  task start and before every batch of edits (a shadow git repo under
  `.aeve/checkpoints` — your own `.git` is never touched). `/undo` reverts the
  last task; `/checkpoints` lists restore points; "revert that" works as a
  sentence because the model has `restore_checkpoint` as a tool.
- **Replies stream token-by-token**, and Stop interrupts the generation
  itself, not just the loop around it.
- **Changes are verified before they're reported.** After execution, every
  touched file is syntax-checked and the project's own test/build command runs
  (pytest / npm test / cargo check / go build / make test, auto-detected).
  Failures feed a bounded fix loop before the task reports done.
- **Multi-file changes are transactions.** `multi_edit` applies a set of edits
  across files all-or-nothing: any failure rolls every edit in the set back.
- **Interrupted tasks resume.** Run state (the chosen approach, files touched,
  recent actions) is journaled durably; `/resume` continues from where the run
  stopped instead of re-paying research from the top.
- **Work lands as git commits.** When the project is a git repo, each task's
  touched files are committed aider-style (`aeve: <task>`; commit only, never
  push). `behaviour.git_auto_commit: false` turns it off.
- **A plan gate before spend.** Deliberate tasks pause with the chosen
  approach for approve/adjust/cancel before execution (`behaviour.plan_gate`).
- **Hooks.** `.aeve/hooks.json` runs your commands at task_start / pre_edit /
  post_edit / verify_failed / task_done; a blocking pre-hook's exit code can
  veto an edit.

## Architecture

3-phase pipeline with triage in front: chat / ask / task routing (0 model
calls on obvious turns), then Memory → Thinking (research + trade-off, skipped
for self-contained tasks) → Execution → Verify → Commit.

| Module | Description |
|--------|-------------|
| `core.py` | `AeveAgent` — the pipeline, plan gate, verify loop, auto-commit |
| `checkpoints.py` | shadow-git checkpoint store: snapshot / restore / undo |
| `gitops.py` | scoped auto-commit to the project's own repository |
| `aeve_server.py` | FastAPI server: chat UI, SSE timeline, slash commands |
| `aeve_mcp.py` | **MCP server**: Aeve's safe edits, graph, memory for other agents |
| `thinking/` | ReAct loops, streaming LLM layer, verification, hooks, run-state |
| `aeve_anchor/` | batch-scoped edits (line_journal), context bundler, fswrite |
| `aeve_graph/` | tree-sitter symbol graph, 55 languages, generic import resolver |
| `memory/` | working + long-term memory, hybrid retrieval, run log |

## Quick start

```bash
pip install -e .            # or: pipx install .   /   uv tool install .
aeve "add a retry to the fetch helper"     # CLI, one task
aeve-server                                # web UI on 127.0.0.1:<port>
aeve-mcp --root /path/to/project           # serve Aeve's tools over MCP
```

Windows: the `Start Aeve.bat` launchers do the same with a venv.

Optional semantic memory (~2 GB of models): `pip install -e .[memory]`.

## Using Aeve from other agents (MCP)

```json
{"mcpServers": {"aeve": {"command": "aeve-mcp", "args": ["--root", "."]}}}
```

Exposes `find_symbol`, `read_symbol`, `edit_with_guard` (the ambiguity-guarded
edit), `multi_edit` (transactional), `search_memory`, `list_checkpoints`,
`restore_checkpoint`.

## Configuration

`settings.json` (see `settings.example.json` for the full shape):

```json
{
  "models":   { "thinking_model": "gemini/gemini-3.1-pro-preview" },
  "api_keys": { "GEMINI_API_KEY": "your-key-here" },
  "behaviour": {
    "deliberation": "auto",
    "streaming": true,
    "verify": "auto",
    "verify_max_rounds": 2,
    "git_auto_commit": true,
    "checkpoints": true,
    "plan_gate": "auto"
  }
}
```

Project-level: `AEVE_RULES.md` (standing instructions, auto-learned from
"from now on…" messages) and `.aeve/hooks.json` (lifecycle hooks).

## Chat commands

`/undo` · `/checkpoints` · `/resume` · `/commit` · `/review` · `/stop` ·
`/model` · `/help`

## Tests

```bash
python -m pytest tests/ -q
```

~215 tests, no API keys or model downloads needed (optional-dep suites skip
themselves). CI runs on Ubuntu and Windows via `.github/workflows/ci.yml`.

## Requirements

- Python ≥ 3.10 · git (for checkpoints and auto-commit; a copy-based
  checkpoint fallback covers machines without it)
- Node.js only for npm-based MCP servers (auto-installed best-effort)

## License

See `LICENSE` (all rights reserved placeholder — swap in MIT/Apache-2.0 if
you decide to open-source).
