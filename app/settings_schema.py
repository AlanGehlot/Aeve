"""
One definition of every setting.

A setting used to exist in up to five places that had to agree by hand: the
`ModelConfig` field, the loader branch in `config.py`, the `SettingsUpdate`
Pydantic model in `aeve_server.py`, the shape `static/js/views/settings.js`
POSTs, and `settings.example.json`. Nothing bound them, and they had drifted:

  * `settings.example.json` shipped a `behaviour` block with eight keys and the
    loader handled three. `verify`, `verify_max_rounds`, `git_auto_commit`,
    `checkpoints` and `plan_gate` had ZERO occurrences in `config.py`, while
    `core.py` read all of them through `getattr(self.config, key, default)` -
    which cannot tell "the user set it" from "the loader never had that key",
    so every one silently returned its default. `README.md` promised that
    `git_auto_commit: false` stops auto-commit and a UI tooltip repeated it.
    It did not.
  * `SettingsUpdate` omitted `behaviour` entirely, so the settings UI could POST
    an approval tier, receive a 200, and have it discarded. `aeve_api.py` had
    already been fixed to handle the field; the field never reached it.

Everything is now derived from `SETTINGS` below. `config.load_settings` applies
it, `aeve_server.SettingsUpdate` takes its fields from `SECTIONS`, and
`tests/test_settings_schema.py` asserts that every key in the shipped example
file is actually loaded - the check that would have caught all of the above.

Adding a setting means adding one row here and one field on `ModelConfig`. The
test fails until both exist.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional, Tuple

BOOL, INT, STR, CHOICE = "bool", "int", "str", "choice"


@dataclass(frozen=True)
class Setting:
    section: str                  #: top-level key in settings.json
    key: str                      #: key within that section
    attr: str                     #: attribute on ModelConfig
    kind: str                     #: BOOL / INT / STR / CHOICE
    default: Any
    choices: Tuple[str, ...] = ()
    lo: Optional[int] = None      #: INT only, inclusive
    hi: Optional[int] = None      #: INT only, inclusive
    doc: str = ""

    @property
    def path(self) -> str:
        return f"{self.section}.{self.key}"


#: Every setting the application reads, in the order it appears in the file.
SETTINGS: Tuple[Setting, ...] = (
    # ---- models ------------------------------------------------------------
    Setting("models", "router_model", "router_model", STR, "gemini/gemini-3.6-flash",
            doc="Cheap model for routing, summaries and directive extraction."),
    Setting("models", "thinking_model", "thinking_model", STR, "gemini/gemini-3.1-pro-preview",
            doc="Main model: research, diagnosis, execution."),
    Setting("models", "flagship_model", "flagship_model", STR, "anthropic/claude-sonnet-5",
            doc="Reserved for the hardest calls."),
    Setting("models", "editor_model", "editor_model", STR, "",
            doc="Turns a described change into SEARCH/REPLACE. Empty = thinking_model."),
    Setting("models", "code_embedder", "code_embedder", STR,
            "ollama/jina/jina-embeddings-v2-base-en",
            doc="Embedder used only by find_symbol / code semantic search. "
                "Separate from memory semantic retrieval."),
    Setting("models", "vector_model", "vector_model", STR, "all-MiniLM-L6-v2",
            doc="Local sentence-transformer for memory embeddings."),
    Setting("models", "reranker_model", "reranker_model", STR,
            "cross-encoder/ms-marco-MiniLM-L-6-v2",
            doc="Local cross-encoder for memory reranking."),
    Setting("models", "api_base", "api_base", STR, "",
            doc="OpenAI-compatible endpoint for a LOCAL model server "
                "(Ollama, LM Studio, llama.cpp, vLLM). Empty = the provider's "
                "hosted endpoint."),
    Setting("models", "fixer_model", "fixer_model", STR, "",
            doc="Cheap LOCAL model for mechanical error fixes after a failed "
                "build (wrong import, undefined name, stray token). It rewrites "
                "only the broken block; misses escalate to thinking_model. Empty "
                "= off. Example: 'ollama/qwen2.5:0.5b-instruct'. Keep it small "
                "(0.5B ~= 500MB RAM; 1.5B ~= 1GB)."),
    Setting("models", "max_context_chars", "max_context_chars", INT, 0, lo=0, hi=100000000,
            doc="Ceiling on the ReAct history size in characters (~4/token) so a "
                "long run stays inside the context window. 0 = built-in default "
                "(~160k). Lower it for a small local model (e.g. 24000 for 8k)."),

    # ---- behaviour ---------------------------------------------------------
    Setting("behaviour", "deliberation", "deliberation", CHOICE, "auto",
            choices=("auto", "always", "never"),
            doc="Whether a task gets the research loop and trade-off matrix."),
    Setting("behaviour", "learn_directives", "learn_directives", BOOL, True,
            doc="Capture standing instructions from a turn for future tasks."),
    Setting("behaviour", "streaming", "streaming", BOOL, True,
            doc="Consume model replies as chunks, so Stop lands mid-generation."),
    Setting("behaviour", "auto_approve", "auto_approve", CHOICE, "off",
            choices=("off", "workspace", "machine", "network", "all"),
            doc="How far up the risk ladder an action runs without asking."),
    Setting("behaviour", "rate_limit_rpm", "rate_limit_rpm", INT, 0, lo=0, hi=600,
            doc="Client-side request throttle. 0 = no throttle."),
    Setting("behaviour", "profiling", "profiling", BOOL, True,
            doc="Write a wall-clock report to logs/perf-*.md per run."),
    Setting("behaviour", "plan_direct", "plan_direct", BOOL, True,
            doc="Plan substantial greenfield builds before executing them."),
    Setting("behaviour", "build_selfcheck", "build_selfcheck", BOOL, True,
            doc="Require compiled languages to actually compile before success."),
    Setting("behaviour", "dag_verify", "dag_verify", CHOICE, "auto",
            choices=("auto", "tool", "off"),
            doc="Cross-file wiring check (every intra-project import resolves; "
                "zero model tokens). The agent can always call `verify_wiring` "
                "itself. 'auto' ALSO runs it automatically after a multi-file "
                "build; 'tool' leaves the decision entirely to the agent; 'off' "
                "never runs it automatically. Legacy true/false map to "
                "auto/off."),
    Setting("behaviour", "sig_check", "sig_check", BOOL, True,
            doc="After the wiring check, verify every cross-file call matches the "
                "callee's real signature (no unexpected keyword, no missing "
                "required arg) -- catches `Commit(tree=...)` vs "
                "`Commit(tree_sha=...)`. Zero model tokens."),
    Setting("behaviour", "flow_refs", "flow_refs", BOOL, True,
            doc="Universal structural layer (aeve_flow repo graph): detect "
                "cross-file wire-breaks in EVERY language (a call that resolves "
                "to no definition -- a name mismatch across files), and expand "
                "each error to its full blast radius (every other site using the "
                "same symbol) so the fixer reconciles the whole seam in one pass "
                "instead of once per caller. Zero model tokens."),
    Setting("behaviour", "import_smoke", "import_smoke", BOOL, True,
            doc="After the wiring check, import the built package in a subprocess "
                "to catch runtime import errors (a bad __init__, circular "
                "import). Zero model tokens."),
    Setting("behaviour", "launch_smoke", "launch_smoke", BOOL, True,
            doc="After imports pass, run the entry point headless with a timeout "
                "to catch crash-on-launch bugs (wrong-arity call, bad attribute) "
                "that import alone misses. A traceback = fix; reaching the "
                "timeout alive = pass. Zero model tokens."),
    Setting("behaviour", "audit", "audit", BOOL, True,
            doc="Route a 'find bugs / audit' request to the fused auditor "
                "(LOCATE-ENRICH-JUDGE-FIX over deterministic signals scored by "
                "how many INDEPENDENT detectors agree at a site) instead of the "
                "ReAct research loop. Detection uses zero model tokens; a fixer "
                "model (if set) only runs when the request also asks to fix."),
    Setting("behaviour", "audit_type_check", "audit_type_check", BOOL, True,
            doc="In an audit, also run the real toolchain type/compile signal. "
                "It is authoritative but O(project) and slower; turn it off to "
                "rely on the graph seams + AST patterns + reachability, which "
                "already catch cross-file breaks with zero model tokens."),
    Setting("behaviour", "scope_guard", "scope_guard", BOOL, True,
            doc="Halt a 'just make it work' build that would SILENTLY replace the "
                "existing implementation instead of repairing it (e.g. rewriting a "
                "broken C-extension as brand-new pure-Python files, editing none of "
                "the real source) and ask the user to confirm scope first. Stands "
                "down on greenfield builds and explicit rewrite requests. Zero "
                "model tokens."),
    Setting("behaviour", "worker_max_seconds", "worker_max_seconds", INT, 120,
            lo=15, hi=1800,
            doc="Wall-clock budget per single-shot DAG worker. When a worker's "
                "file exceeds the token cap it continues in rounds; past this "
                "budget it stops continuing and writes what it has, so a huge or "
                "over-scoped file can't grind silently for minutes (which reads as "
                "a hang). Verify/fixer catches any truncation."),
    Setting("behaviour", "worker_max_continuations", "worker_max_continuations",
            INT, 3, lo=0, hi=10,
            doc="Max continuation rounds a single-shot worker may take when its "
                "file exceeds the model's token cap. Higher completes very large "
                "files; lower fails faster on an over-scoped one."),
    Setting("behaviour", "api_concurrency", "api_concurrency", INT, 24, lo=1,
            hi=1000,
            doc="Max CONCURRENT in-flight hosted-API requests. Providers limit "
                "CONCURRENCY, not per-minute volume — as requests finish, new "
                "ones take their place — so this governs multi-agent fan-out "
                "throughput. Set it to your provider's concurrent limit (e.g. "
                "DeepInfra ~200) for full speed; lower it for a stricter tier. "
                "AEVE_API_CONCURRENCY env overrides."),

    # -- the five that were documented, shipped, and never loaded ------------
    Setting("behaviour", "verify", "verify", STR, "auto",
            doc="Verification after execution: 'off', 'auto' (syntax + detected "
                "checks), or an explicit command such as 'pytest -q'. 'off' "
                "disables BOTH verification loops - see verify_max_retries."),
    Setting("behaviour", "verify_max_rounds", "verify_max_rounds", INT, 2, lo=0, hi=5,
            doc="How many times the OUTER loop may hand failures back to the "
                "model after execution finishes."),
    Setting("behaviour", "verify_max_retries", "verify_max_retries", INT, 2, lo=0, hi=5,
            doc="How many times the INNER loop may re-prompt on a bad edit, "
                "during execution. Distinct from verify_max_rounds: this one "
                "fires between tool calls, that one after the phase."),
    Setting("behaviour", "verify_edits", "verify_edits", BOOL, True,
            doc="Run the INNER per-edit syntax check. Also forced off by "
                "verify: 'off'."),
    Setting("behaviour", "git_auto_commit", "git_auto_commit", BOOL, True,
            doc="Commit successful task output to the project's own git repo."),
    Setting("behaviour", "checkpoints", "checkpoints", BOOL, True,
            doc="Take shadow-git recovery points at task start and before edit "
                "batches. Turning this off disables undo."),
    Setting("behaviour", "plan_gate", "plan_gate", CHOICE, "auto",
            choices=("auto", "always", "never"),
            doc="Show the chosen approach for approval before execution spends "
                "tokens. 'auto' skips it when the trade-off matrix already asked."),
    Setting("behaviour", "active_set", "active_set", BOOL, True,
            doc="Track what 'it' refers to across turns."),

    # ---- memory ------------------------------------------------------------
    Setting("memory", "retrieval", "memory_retrieval", CHOICE, "select",
            choices=("select", "vector"),
            doc="Long-term memory strategy."),
    Setting("memory", "rerank", "memory_rerank", BOOL, False,
            doc="Run the cross-encoder reranker."),
    Setting("memory", "full_scan_max", "memory_full_scan_max", INT, 800, lo=1, hi=100000,
            doc="At or below this many memories, every summary goes to the "
                "model and no prefilter runs."),
    Setting("memory", "prefilter_k", "memory_prefilter_k", INT, 150, lo=1, hi=10000,
            doc="Above full_scan_max, how many candidates to consider."),
    Setting("memory", "semantic_prefilter", "memory_semantic_prefilter", BOOL, True,
            doc="Fuse a semantic ranking with FTS5 before the LLM selector."),
    Setting("memory", "semantic_tier", "memory_semantic_tier", CHOICE, "accurate",
            choices=("fast", "accurate")),
    Setting("memory", "semantic_model", "memory_semantic_model", STR,
            "google/embeddinggemma-300m"),
)

#: Top-level sections a settings POST may carry. Derived, so a new section
#: cannot be added to SETTINGS and silently dropped by the HTTP layer.
SECTIONS: Tuple[str, ...] = tuple(dict.fromkeys(s.section for s in SETTINGS))

#: Sections that are NOT described by SETTINGS but are still accepted on the
#: wire (they are stored as opaque blobs rather than mapped onto ModelConfig).
PASSTHROUGH_SECTIONS: Tuple[str, ...] = (
    "api_keys", "customizations", "browser", "app", "mcp", "theme",
    "projects", "active_project_id",
)

BY_PATH = {s.path: s for s in SETTINGS}


def coerce(setting: Setting, value: Any):
    """(ok, cleaned). Rejects rather than guesses - a bad value keeps the default."""
    if setting.kind is BOOL:
        return (True, value) if isinstance(value, bool) else (False, None)
    if setting.kind is INT:
        if isinstance(value, bool) or not isinstance(value, int):
            return False, None
        lo = setting.lo if setting.lo is not None else value
        hi = setting.hi if setting.hi is not None else value
        return True, max(lo, min(hi, value))
    if setting.kind is CHOICE:
        # A setting that USED to be a bool keeps working after it grows a third
        # state. `dag_verify: true` in an existing settings.json must not become
        # "not a valid choice -> silently reverted to the default"; the user set
        # it deliberately. First and last choice are the on/off poles by
        # convention, and case is not the user's problem.
        if isinstance(value, bool):
            return (True, setting.choices[0] if value else setting.choices[-1])
        if isinstance(value, str) and value not in setting.choices:
            lowered = value.strip().lower()
            if lowered in setting.choices:
                return True, lowered
        return (True, value) if value in setting.choices else (False, None)
    return (True, value) if isinstance(value, str) else (False, None)


def apply(config, data: dict, on_reject=None) -> int:
    """Apply a parsed settings.json onto a ModelConfig. Returns how many landed.

    `on_reject(setting, value)` is called for a present-but-invalid value, so a
    typo is reported rather than silently becoming the default - the failure
    mode this module exists to end.
    """
    applied = 0
    for s in SETTINGS:
        section = data.get(s.section)
        if not isinstance(section, dict) or s.key not in section:
            continue
        ok, cleaned = coerce(s, section[s.key])
        if not ok:
            if on_reject:
                on_reject(s, section[s.key])
            continue
        setattr(config, s.attr, cleaned)
        applied += 1
    return applied


def example_document() -> dict:
    """settings.example.json, generated. Never hand-edited, never out of date."""
    out: dict = {}
    for s in SETTINGS:
        out.setdefault(s.section, {})[s.key] = s.default
    # Provider keys. Unlike SETTINGS above this is a hand-kept list, so it can
    # drift the way everything else here used to: a name listed but read by
    # nothing renders a field in the settings UI that does nothing, and a name
    # read but not listed cannot be set from the UI at all.
    #
    # BRAVE_API_KEY was the first kind. Nothing in the tree read it -- the web
    # search module (`thinking/web_tools.py`, Google Programmable Search with a
    # DuckDuckGo fallback) replaced whatever used it, and that module is itself
    # not registered as a tool, so Aeve has no web access today. If web search is
    # wired up, add GOOGLE_SEARCH_API_KEY and GOOGLE_SEARCH_CX here at the same
    # time -- `web_tools._google_creds` reads them from the environment, which is
    # where `config.load_settings` puts everything under api_keys.
    out["api_keys"] = {k: "" for k in ("ANTHROPIC_API_KEY",
                                       "OPENAI_API_KEY", "GEMINI_API_KEY",
                                       "OPENROUTER_API_KEY", "DEEPINFRA_API_KEY")}
    out["mcp"] = {"config_path": "mcp_config.json"}
    out["projects"] = []
    out["active_project_id"] = None
    return out


def describe() -> str:
    """Human-readable table of every setting. Used by docs and `--help`."""
    rows = []
    for s in SETTINGS:
        allowed = ("|".join(s.choices) if s.choices
                   else f"{s.lo}..{s.hi}" if s.lo is not None else s.kind)
        rows.append(f"{s.path:34s} {str(s.default):24s} {allowed:22s} {s.doc}")
    return "\n".join(rows)
