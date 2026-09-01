"""
Global Configuration for Aeve.
Reads from settings.json and sets environment variables for API keys.
"""
import logging
import os
import json
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import List, Dict, Optional
from pathlib import Path

logger = logging.getLogger(__name__)
_settings_migration_lock = threading.Lock()
SETTINGS_LOCK = threading.RLock()


def settings_path() -> Path:
    """Return the stable per-user location for mutable application settings."""
    import bootstrap
    return bootstrap.get_app_dir() / "settings.json"


def _legacy_settings_path() -> Path:
    return Path(__file__).parent / "settings.json"


def _migrate_legacy_settings() -> Path:
    """Copy a checkout-era config once before any reader/writer observes it."""
    target, legacy = settings_path(), _legacy_settings_path()
    try:
        with _settings_migration_lock:
            if not target.exists() and legacy.exists():
                import shutil
                # tempfile's random-name loop can stall on a locked-down Windows
                # profile.  The process/time name is sufficient here because this
                # migration is already serialised in-process and os.replace is
                # atomic.
                tmp = target.parent / f".settings_{os.getpid()}_{time.time_ns()}.migrating"
                try:
                    shutil.copy2(legacy, tmp)
                    os.replace(tmp, target)
                finally:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
    except OSError as e:
        # A locked-down profile must not make the app unbootable.  Continue
        # using the readable checkout file; an explicit future save can report
        # the permission problem instead of silently discarding settings.
        logger.warning("Could not migrate settings to app data: %s", e)
        return legacy
    return target


def settings_storage_status() -> dict:
    """Report where settings are being read/written and any migration fallback."""
    selected = _migrate_legacy_settings()
    preferred = settings_path()
    fallback = selected != preferred
    return {
        "path": str(selected),
        "preferred_path": str(preferred),
        "fallback": fallback,
        "warning": ("Aeve could not write its normal app-data folder; settings are "
                    "temporarily using the checkout file." if fallback else ""),
    }


@dataclass
class ThemeConfig:
    bg_dark: str = "#0f111a"
    bg_main: str = "#161925"
    bg_hover: str = "#1e2233"
    text_primary: str = "#e2e8f0"
    text_secondary: str = "#94a3b8"
    border_color: str = "#2a2e45"
    accent_blue: str = "#3b82f6"

@dataclass
class ModelConfig:
    router_model: str = "gemini/gemini-3.6-flash"
    thinking_model: str = "gemini/gemini-3.1-pro-preview"
    flagship_model: str = "anthropic/claude-sonnet-5"
    # Tiered routing. Every call previously used thinking_model, including
    # mechanical ones a cheap model handles identically.
    #   router  - directive extraction, memory selection, summaries
    #   thinking- research, diagnosis, trade-offs
    #   editor  - turning a described change into SEARCH/REPLACE. Cheap here
    #             because the bundle is ~600 tokens, not a whole file.
    #   flagship- reserved for the hardest calls; was loaded and never read
    editor_model: str = ""          # empty = fall back to thinking_model
    # Cheap LOCAL model for mechanical error fixes (wrong import, undefined name,
    # a stray token) after a build fails verification. It rewrites only the
    # affected block; every fix is re-checked and anything it misses escalates to
    # thinking_model, so a weak model here is safe. Empty = feature off (escalate
    # straight to thinking_model). Example: "ollama/qwen2.5:0.5b-instruct".
    fixer_model: str = ""
    # Post-build deterministic gates (zero model tokens on success).
    # Cross-file wiring check. Three modes, not a switch:
    #   "auto" - the model can call `verify_wiring` whenever it wants, AND a
    #            cheap safety net runs after a multi-file build. (default)
    #   "tool" - model-decided ONLY. Nothing runs automatically. Pick this if
    #            you want the agent to own the decision entirely.
    #   "off"  - the tool is still callable; nothing is ever automatic.
    # Legacy True/False are accepted and map to "auto"/"off".
    dag_verify: str = "auto"         # "auto" | "tool" | "off"
    sig_check: bool = True           # cross-file call signatures match definitions
    flow_refs: bool = True           # universal structural layer (aeve_flow repo
                                     # graph): multi-language wire-breaks + blast-
                                     # radius expansion so the fixer fixes the whole
                                     # seam in one pass, not one caller at a time
    import_smoke: bool = True        # import the built package to catch run errors
    launch_smoke: bool = True        # run the entry point headless to catch
                                     # crash-on-launch bugs (wrong arity, bad attr)
    audit: bool = True               # route "find bugs / audit" requests to the
                                     # fused auditor (signal-scored find_bugs)
                                     # instead of the ReAct research loop
    audit_type_check: bool = True    # in an audit, also run the real toolchain
                                     # type/compile signal (slower); off = rely on
                                     # graph seams + AST patterns + reachability
    scope_guard: bool = True         # halt a "just make it work" build that would
                                     # SILENTLY replace the existing implementation
                                     # (e.g. rewrite a C-extension as new .py files)
                                     # and ask the user to confirm scope first
    worker_max_seconds: int = 120    # wall-clock budget per single-shot DAG worker;
                                     # past it, stop the truncation-continuation
                                     # loop so a huge/over-scoped file can't grind
                                     # silently for minutes (reads as a hang)
    worker_max_continuations: int = 3  # max continuation rounds when a worker's
                                       # file exceeds the token cap
    api_concurrency: int = 24          # max CONCURRENT in-flight hosted-API
                                       # requests (what providers actually limit;
                                       # slots free as requests finish). Set to
                                       # your provider's concurrent limit for full
                                       # fan-out throughput. 0 = built-in default.
                                       # AEVE_API_CONCURRENCY env overrides.
    # Canonical-diff unit cache. OFF by default (consumer build): the parsed/
    # canonicalised IR is derived customer IP, so it stays entirely in RAM and is
    # regenerated on the fly -- nothing proprietary touches disk. A B2B build sets
    # canon_cache=True to persist it (huge mono-repos where re-parsing every run is
    # too slow); it is stored as compressed BINARY, Fernet-encrypted when
    # canon_cache_encrypt=True. Never plaintext JSON.
    canon_cache: bool = False
    canon_cache_encrypt: bool = False
    canon_cache_path: str = ""         # empty = <app_dir>/canon_cache.bin
    # Cold-lane (no git baseline) localizer: the symptom is translated to hints and
    # canonical-IR functions are ranked LEXICALLY by default (fast, offline, no
    # model download, and the IR already erased names so it is rename-robust).
    # DOMAIN LOCALIZER: a semantic vector rank (code_embedder) fused with the lexical
    # rank via RRF. This is what makes localization SEMANTIC — "iterating over request
    # headers halts" ranks the request-header function to the top even when it shares
    # no keywords with the prompt, so the fixer (the "sniper") is handed the RIGHT ~200
    # lines to read instead of whatever merely keyword-matched. ON by default, but it
    # SELF-DISABLES when no embedder is present (_rank_vector -> sp.available() is
    # False -> lexical only), so the B2B/consumer machine with no model pays nothing;
    # a machine that already runs the embedder (this one loads jina via Ollama at
    # launch) gets the domain rank for free. Set False to force lexical-only.
    cold_vector_localize: bool = True
    # CUSTOM verified baseline (thinking/snapshot.py): a git-independent known-good
    # snapshot so the deterministic diff+revert lane fires for repos with no usable
    # git history (B2B). The baseline holds the customer's source, so it is stored
    # encrypted-binary by default (never plaintext). auto_baseline captures the repo
    # automatically the first time an audit ends with NO findings (a defensible
    # known-good moment) so every later run gets the fast lane; off by default so
    # capture is always a deliberate act until you opt in.
    baseline_encrypt: bool = True
    auto_baseline: bool = False
    # Code-symbol embeddings are intentionally independent from memory.  Code
    # search benefits from Jina's code-aware representation; routing it through
    # the memory tier made find_symbol silently change whenever memory settings
    # changed (and an Ollama/Nomic experiment accidentally became global).
    # Backend by prefix: "ollama/…" (HTTP to a local Ollama server, the default),
    # "onnx/<dir-or-hf-id>" (in-process ONNX Runtime — export INT8 once with
    #   `python -m memory.onnx_embedder export <hf_id> <dir>` for ~2-4x CPU speed,
    #   no HTTP hop; lets the cold-lane localizer embed a bigger corpus per run),
    # "llamacpp/…" (in-process llama.cpp), or a bare HF id / local path
    # (sentence-transformers). All duck-type encode(); switching is config-only.
    code_embedder: str = "ollama/jina/jina-embeddings-v2-base-en"
    vector_model: str = "all-MiniLM-L6-v2"
    reranker_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"

    # Cross-encoder decision thresholds. The reranker filters on its own and
    # only escalates to the LLM selector when it is unsure:
    #   rerank_floor      below this score a candidate is dropped outright
    #   rerank_confident  top score must clear this to skip the LLM
    #   rerank_margin     required gap between the last kept and first dropped
    rerank_floor: float = 0.0
    rerank_confident: float = 2.0
    rerank_margin: float = 1.0

    # How long-term memory is retrieved.
    #   "select" - narrow with FTS5 only when the corpus is large, then let one
    #              cheap model call pick from the summaries. No embedding model,
    #              no FAISS, no cross-encoder.
    #   "vector" - the original dense+sparse+cross-encoder funnel.
    # Measured at realistic corpus sizes the funnel cannot gain recall over
    # reading every summary, because below memory_full_scan_max nothing can be
    # missed at all. See bench_memory_eval.py and memory/select.py.
    memory_retrieval: str = "select"
    memory_full_scan_max: int = 800     # <= this many memories: skip retrieval
    memory_prefilter_k: int = 150       # above it: FTS5 candidates to consider

    # Meaning-based net for memory's large-corpus prefilter (only n > full_scan_max).
    # Below that size it NEVER runs: the LLM selector already reads every summary, so an
    # embedder cannot add recall, only cost. Above it, FTS5 keyword is the sole net and a
    # vibe query with no shared words slips through before the model sees it; this fuses a
    # semantic ranking of the full scoped corpus beside FTS5 (RRF), and the LLM still decides.
    # Guarded: a no-op unless sentence-transformers is importable. See memory/semantic_prefilter.py.
    memory_semantic_prefilter: bool = True
    # User-facing embedder TIER. The UI shows ONLY friendly labels, never model names:
    #   "fast"     -> a lighter, quicker model (lower recall on vague queries)
    #   "accurate" -> a stronger model, a little slower, best recall  (DEFAULT)
    # Tier -> model is SEMANTIC_TIERS below. memory_semantic_model, if set, is an ADVANCED
    # override (explicit HF id or local path — e.g. a bundled model for air-gapped installs).
    memory_semantic_tier: str = "accurate"
    memory_semantic_model: str = "google/embeddinggemma-300m"

    # Whether the cross-encoder rerank stage runs at all in "vector" mode.
    # OFF by default on measured evidence (bench_memory_eval.py, 107 memories,
    # 35 queries, real models):
    #
    #   stage 1 alone (hybrid RRF)   R@5 91%  R@20 100%  MRR 0.80     25ms
    #   + cross-encoder, no floor    R@5 91%  R@20  94%  MRR 0.79   3581ms
    #   + cross-encoder, as shipped  R@5 43%  R@20  43%  MRR 0.41   2544ms
    #
    # It does not improve ranking, it loses 6 points of recall by demoting
    # correct answers out of the top-k, and it costs ~145x the latency of the
    # retriever it is filtering. With the default floor of 0.0 it was also
    # discarding everything on any query whose wording differed from the stored
    # text. Stage 1's fused order goes straight to the selector instead.
    memory_rerank: bool = False
    
    # When on, Aeve captures standing instructions from your messages
    # ("from now on...", "never...") into AEVE_RULES.md and applies them to
    # later tasks. Set false to stop learning; existing rules stay until you
    # delete them from that file.
    # How much Aeve may approve on your behalf when a command needs confirmation.
    #
    #   "off"       ask every time (default)
    #   "workspace" auto-approve effects confined to the project directory —
    #               `rm -rf build`, `chmod +x run.sh`. Not sudo, not push.
    #   "machine"   also auto-approve local-machine changes (sudo, systemctl,
    #               kill, mounts)
    #   "network"   also auto-approve anything that reaches out (git push,
    #               npm publish, ssh, pip install)
    #   "all"       auto-approve every confirmation
    #
    # A DENY verdict is NEVER auto-approved at any tier — that is not a
    # question being asked, it is a refusal. See security.auto_approves().
    auto_approve: str = "off"

    # Run a syntax/compile check on every file the execution phase edited
    # before accepting it as finished. A failure is fed back so the agent can
    # fix it, at most `verify_max_retries` times, then the run completes anyway
    # (a check that can block forever is worse than no check — a missing
    # toolchain would strand every run).
    verify_edits: bool = True
    verify_max_retries: int = 2

    # ---- verification, both loops -----------------------------------------
    #
    # There are TWO verification loops and they are not the same thing:
    #
    #   INNER  output_orchestrator._verify_edits — fires BETWEEN tool calls
    #          during execution, syntax-checks what was just edited, and hands
    #          the failure straight back to the model. Bounded by
    #          verify_max_retries.
    #   OUTER  core._execute_with_verification — fires AFTER the execution
    #          phase, runs the project's real checks over every touched file,
    #          and re-enters execution with the report. Bounded by
    #          verify_max_rounds.
    #
    # `verify` is the master switch and governs BOTH. It used to govern only
    # the outer one — and it was not even loaded from settings.json, so
    # `"verify": "off"` did nothing at all while the README said otherwise.
    #   "off"    neither loop runs
    #   "auto"   syntax/compile checks, detected per file type
    #   <cmd>    an explicit command, e.g. "pytest -q" or "npm test"
    verify: str = "auto"
    verify_max_rounds: int = 2

    # Commit successful task output to the PROJECT's own git repository. This
    # is history, and is distinct from `checkpoints`, which is recovery and
    # uses a shadow repo that never touches the user's .git.
    #
    # Shipped in settings.example.json and documented in the README as the way
    # to stop Aeve committing to your repo; it had no field and no loader, so
    # setting it false left auto-commit on.
    git_auto_commit: bool = True

    # Shadow-git recovery points at task start and before each edit batch.
    # Turning this off disables undo — list_checkpoints/restore_checkpoint have
    # nothing to restore.
    checkpoints: bool = True

    # Show the chosen approach for approval BEFORE execution spends tokens.
    #   auto   gate deliberate tasks whose trade-off matrix did not already ask
    #   always gate every task
    #   never  never gate
    # An unattended run proceeds on timeout, so the gate never strands a run.
    plan_gate: str = "auto"

    # Track what "it" refers to across turns (thinking/active_set.py).
    active_set: bool = True

    # OpenAI-compatible base URL for a LOCAL model server — Ollama
    # (http://127.0.0.1:11434/v1), LM Studio (http://127.0.0.1:1234/v1),
    # llama.cpp, vLLM. Empty means the provider's own hosted endpoint.
    #
    # Aeve's pitch is that your code stays on your machine, and until now that
    # was true of retrieval only: the symbol graph, embeddings and reranker all
    # run locally, while every GENERATION call went to a hosted provider. One
    # field closes that, because thinking/llm.py already forwards **kw to
    # litellm and litellm already understands api_base.
    api_base: str = ""

    # Hard ceiling on the ReAct history size, in characters (~4 chars/token), to
    # keep a long run from outgrowing the model's context window. 0 = the built-in
    # default (~160k chars ≈ 40k tokens). LOWER IT for a small local model, e.g.
    # 24000 for an 8k-token window. thinking/context_budget.py elides the oldest
    # tool-result text once the history crosses this, keeping recent results whole.
    max_context_chars: int = 0

    # Consume the research-phase reply as it is generated instead of waiting
    # for the whole thing. The visible effect is that a Stop lands mid-reply
    # rather than after it; the return shape is identical either way. Turn it
    # off if a provider's chunked tool-call arguments ever reassemble wrong.
    streaming: bool = True

    # Cap on model calls started per minute (0 = no cap). Paces every LLM
    # request so a free provider tier's RPM limit isn't tripped mid-run. Set
    # from the control next to the send button; see thinking/ratelimit.py.
    rate_limit_rpm: int = 0

    # Write a per-run wall-clock timing report to logs/perf-*.md ("where did the
    # time go": model calls, throttle waits, tools). See thinking/profiler.py.
    profiling: bool = True

    learn_directives: bool = True

    # How much thinking a coding task gets before execution.
    #   auto   - triage decides per task: self-contained work goes straight to
    #            execution; architectural work keeps research + trade-off.
    #   always - every task runs the full research + trade-off pipeline.
    #   never  - every task goes straight to execution.
    # On slow/free model tiers the research + trade-off stages cost 60-90s per
    # task, which is why auto is the default.
    deliberation: str = "auto"

    # A greenfield / self-contained build skips the research + trade-off stages
    # (nothing on disk to study) — but it still benefits from deciding the file
    # layout BEFORE writing code. When on, a substantial direct task first
    # drafts a concrete implementation plan (the files it will create and the
    # build order), which is shown at the approval gate and handed to execution
    # so the model builds methodically instead of improvising the structure
    # mid-run and re-reading its own half-written files. Small scoped fixes are
    # unaffected — they never trigger a plan. One extra model call when it does.
    plan_direct: bool = True

    # After a PLANNED build is written and its files parse, run one focused pass
    # that proves it actually RUNS: write a small non-interactive test or smoke
    # check (per the plan's Verification), run it, and fix real failures — the
    # step that turns "it compiles" into "it works", and catches the runtime
    # bugs a syntax check never will. Only fires when a plan was produced (so
    # only for substantial builds), and reuses the execution + fix machinery.
    # Off = stop at syntax/compile verification, as before.
    build_selfcheck: bool = True

    projects: List[Dict[str, str]] = field(default_factory=list)
    active_project_id: Optional[str] = None
    theme: ThemeConfig = field(default_factory=ThemeConfig)


#: The two shipped semantic-memory tiers. Values are model ids OR local folder paths — for an
#: air-gapped install, bundle the weights and point the value at the local path so nothing is
#: downloaded at runtime. The UI never shows these names; it shows SEMANTIC_TIER_LABELS.
#: Benchmark (bench_memory_eval corpus, 2.5k memories, pool recall@150): both reach ~1.0; "fast"
#: (arctic-m, Apache-2.0, ~128ms) ties "accurate" (gemma, ~156ms) at today's scale, and accurate
#: holds its lead as the corpus/query difficulty grows. gemma is gated — bundle it for shipping.
SEMANTIC_TIERS = {
    # Fast is deliberately local SentenceTransformers, not a hidden Ollama
    # dependency.  Ollama/Nomic remains usable via memory.semantic_model when
    # the user explicitly chooses it.
    "fast":     "sentence-transformers/all-MiniLM-L6-v2",
    "accurate": "google/embeddinggemma-300m",
}
SEMANTIC_TIER_LABELS = {
    "fast":     "Fast (less accurate)",
    "accurate": "Highly accurate (a little slower)",
}
SEMANTIC_TIER_DEFAULT = "accurate"


def resolve_semantic_model(config) -> str:
    """The embedder the memory prefilter should load: an explicit memory_semantic_model wins
    (advanced / bundled-path override); otherwise the tier maps to a model. Unknown tier ->
    the accurate default."""
    override = (getattr(config, "memory_semantic_model", "") or "").strip()
    if override:
        return override
    tier = (getattr(config, "memory_semantic_tier", SEMANTIC_TIER_DEFAULT) or
            SEMANTIC_TIER_DEFAULT).lower()
    return SEMANTIC_TIERS.get(tier, SEMANTIC_TIERS[SEMANTIC_TIER_DEFAULT])


def get_memory_db_path(project_id: Optional[str] = None) -> str:
    """Memory DB for ``project_id`` (or the active project when omitted)."""
    import os
    import bootstrap
    from pathlib import Path
    
    selected_id = project_id if project_id is not None else DEFAULT_CONFIG.active_project_id
    if selected_id:
        project = next((p for p in DEFAULT_CONFIG.projects if p.get("id") == selected_id), None)
        if project:
            ps = [p for p in (project.get("paths") or []) if p]
            if not ps and project.get("path"):
                ps = [project["path"]]
                
            if ps and os.path.isdir(ps[0]):
                try:
                    # Project metadata is user-editable.  Do not let a
                    # `.aeve` symlink redirect memory writes outside it.
                    from security import safe_join, PathNotAllowed
                    p_dir = safe_join(ps[0], ".aeve")
                    p_dir.mkdir(parents=True, exist_ok=True)
                    p_dir = safe_join(ps[0], ".aeve")
                    return str(p_dir / "aeve_memory.db")
                except (OSError, PathNotAllowed):
                    pass
                
    app_dir = bootstrap.get_app_dir()
    return str(app_dir / "aeve_memory.db")


def _normalise_projects(raw_projects) -> List[Dict[str, str]]:
    """Keep hand-edited settings from turning project routes into KeyErrors."""
    if not isinstance(raw_projects, list):
        return []
    clean, seen = [], set()
    for project in raw_projects:
        if not isinstance(project, dict):
            continue
        project_id = project.get("id")
        if not isinstance(project_id, str) or not project_id or project_id in seen:
            continue
        raw_paths = project.get("paths")
        if not isinstance(raw_paths, list):
            raw_paths = [project.get("path")]
        paths = []
        for path in raw_paths:
            if not isinstance(path, str) or not path.strip():
                continue
            resolved = os.path.realpath(os.path.abspath(path.strip()))
            if resolved not in paths:
                paths.append(resolved)
        if not paths:
            continue
        seen.add(project_id)
        clean.append({
            "id": project_id,
            "name": str(project.get("name") or os.path.basename(paths[0]) or "Project"),
            "path": paths[0],
            "paths": paths,
        })
    return clean

def load_settings() -> ModelConfig:
    settings_file = _migrate_legacy_settings()
    
    # Defaults
    config = ModelConfig()
    
    if settings_file.exists():
        try:
            with open(settings_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
                
            # Every mapped setting, from one definition. The hand-written
            # branches this replaced covered three of the eight `behaviour`
            # keys that settings.example.json ships, and there was nothing to
            # notice the other five — they reached core.py through
            # getattr(config, key, default), which cannot tell "the user set
            # it" from "the loader never had that key".
            import settings_schema

            def _reject(setting, value):
                allowed = ("one of " + "/".join(setting.choices) if setting.choices
                           else f"{setting.lo}..{setting.hi}" if setting.lo is not None
                           else setting.kind)
                logger.warning(
                    f"settings.json: {setting.path} = {value!r} is not valid "
                    f"({allowed}); keeping the default {setting.default!r}.")

            settings_schema.apply(config, data, on_reject=_reject)

            # Projects are a list of opaque dicts, not a mapped scalar.
            if "projects" in data:
                config.projects = _normalise_projects(data["projects"])
            if "active_project_id" in data and any(
                    p["id"] == data["active_project_id"] for p in config.projects):
                config.active_project_id = data["active_project_id"]

            # Load Theme
            if "theme" in data:
                t = data["theme"]
                config.theme = ThemeConfig(
                    bg_dark=t.get("bg_dark", "#0f111a"),
                    bg_main=t.get("bg_main", "#161925"),
                    bg_hover=t.get("bg_hover", "#1e2233"),
                    text_primary=t.get("text_primary", "#e2e8f0"),
                    text_secondary=t.get("text_secondary", "#94a3b8"),
                    border_color=t.get("border_color", "#2a2e45"),
                    accent_blue=t.get("accent_blue", "#3b82f6")
                )
                
            # Load API Keys into environment so LiteLLM and MCP servers can
            # use them seamlessly. Stored values may be encrypted at rest
            # (secretstore, "enc1:" prefix) — decrypt on the way into the
            # environment; plaintext legacy values pass through unchanged and
            # are migrated to encrypted storage below.
            api_keys = data.get("api_keys", {})
            plaintext_found = False
            for key, value in api_keys.items():
                if not value or value == "your_api_key_here":
                    continue
                try:
                    import secretstore
                    if not secretstore.is_encrypted(value):
                        plaintext_found = True
                    real = secretstore.decrypt(value)
                except Exception:
                    real = value
                if real:
                    os.environ[key] = real

            # Do not encrypt/rewrite during startup.  DPAPI/Fernet setup can
            # block (or prompt/fail) on a locked-down desktop, and this loader
            # runs while the UI server is coming up.  Explicit settings saves
            # already encrypt changed keys; a legacy plaintext value is safely
            # migrated on that next user-initiated write instead.
            if plaintext_found:
                logger.info("Plaintext API keys will be encrypted on the next settings save.")

        except Exception as e:
            print(f"Error loading settings.json: {e}")

    return config


def _encrypt_api_keys_in_place(settings_path: Path) -> None:
    """Re-write settings.json with every real api_key value encrypted."""
    import secretstore
    with open(settings_path, 'r', encoding='utf-8') as f:
        data = json.load(f)
    keys = data.get("api_keys") or {}
    changed = False
    for k, v in keys.items():
        if v and v != "your_api_key_here" and not secretstore.is_encrypted(v):
            keys[k] = secretstore.encrypt(v)
            changed = changed or secretstore.is_encrypted(keys[k])
    if not changed:
        return
    data["api_keys"] = keys
    # Same atomic pattern as save_settings: temp file + os.replace, so a
    # crash mid-write can never lose the settings file.
    base_dir = settings_path.parent
    temp_fd, temp_path = tempfile.mkstemp(dir=base_dir, prefix="settings_",
                                          suffix=".tmp", text=True)
    try:
        with open(temp_fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=4)
        os.replace(temp_path, settings_path)
    except Exception:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass
        raise

def _save_settings_unlocked(config: ModelConfig):
    settings_file = _migrate_legacy_settings()
    
    # Read existing to preserve api keys, mcp, and other unmanaged fields
    data = {}
    if settings_file.exists():
        try:
            with open(settings_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except Exception:
            pass
            
    # Settings are loaded from the declarative schema above, so save through
    # that same schema.  The old hand-maintained subset silently discarded
    # changes made in the Settings UI (editor model, api_base, streaming,
    # verification, checkpoint policy, and most memory settings) on the next
    # unrelated save.
    import settings_schema
    for setting in settings_schema.SETTINGS:
        data.setdefault(setting.section, {})[setting.key] = getattr(config, setting.attr)

    data["projects"] = config.projects
    data["active_project_id"] = config.active_project_id
    
    data["theme"] = {
        "bg_dark": config.theme.bg_dark,
        "bg_main": config.theme.bg_main,
        "bg_hover": config.theme.bg_hover,
        "text_primary": config.theme.text_primary,
        "text_secondary": config.theme.text_secondary,
        "border_color": config.theme.border_color,
        "accent_blue": config.theme.accent_blue
    }
    
    # Atomic write using a temporary file and os.replace
    temp_fd, temp_file_path = tempfile.mkstemp(dir=settings_file.parent, prefix="settings_", suffix=".tmp", text=True)
    try:
        with open(temp_fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=4)
        os.replace(temp_file_path, settings_file)
    except Exception:
        if os.path.exists(temp_file_path):
            try:
                os.remove(temp_file_path)
            except OSError:
                pass
        raise


def save_settings(config: ModelConfig):
    """Serialize all read-modify-replace writes to the shared settings file."""
    with SETTINGS_LOCK:
        _save_settings_unlocked(config)

# Global config instance loaded at startup
DEFAULT_CONFIG = load_settings()

DEFAULT_CONFIG.checkpoints = False
