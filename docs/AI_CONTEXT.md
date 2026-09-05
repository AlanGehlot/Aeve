# Aeve Codebase & AI Context Guide

This document contains essential context, architectural details, and a record of recent fixes for the Aeve repository. New AI chat agents should read this file to immediately understand the project structure and recent work history.

## 1. Overview
Aeve is an advanced, agentic AI coding system designed for B2B SaaS enterprise environments. It features a multi-phase execution pipeline (Triage -> Memory/Research -> Planning -> Execution) and heavily utilizes a Directed Acyclic Graph (DAG) system for parallel, multi-agent code generation.

## 2. Core Architecture & Key Modules

*   **`core.py`**: The main orchestrator. It processes user requests (`process_user_request`), manages the budget, records history, and triggers the different phases. It controls the `_plan_gate` (asking the user for confirmation) and the fallback between inline execution and the DAG system.
*   **`thinking/triage.py`**: Determines if a user prompt is `CHAT` or a `TASK`. If `TASK`, it assigns a depth of `DIRECT` (immediate execution) or `DELIBERATE` (requires deep research and tradeoff planning). It uses heuristic regexes (like `NEW_ARTIFACT_STRONG`) to detect greenfield projects.
*   **`thinking/planner.py`**: Contains `wants_plan()` and `plan_task()`. It decides if a task requires a full file-by-file implementation plan and generates it.
*   **`thinking/orchestrator.py` & `thinking/tradeoff.py`**: Handles the heavy "thinking" phase. `tradeoff.py` generates a `TradeOffMatrix` of architectural options for the user using the `instructor` library.
*   **`thinking/scope_guard.py`**: Prevents the greenfield DAG system from accidentally overwriting existing project files by detecting if the user intent is to fix an existing codebase (`is_fix_existing`).
*   **`thinking/llm.py` & `thinking/ratelimit.py`**: Wrappers and rate-limiters for LLM calls (via `litellm`). Rate limits are enforced via an asyncio Semaphore monkey-patch.
*   **`memory/`**: Contains the RAG/memory pipeline, including `bm25_search.py`, `vector_search.py`, `sqlite_store.py`, and `llm_router.py`.
*   **`c2e_web.py` / `web_locator.py`**: Custom execution tools. Contains AST logic via `tree-sitter` (specifically `polyglot_func_map(src, path)`).

## 3. The DAG System & Blackboard
Aeve utilizes a highly efficient **DAG (Directed Acyclic Graph) System** for complex builds. 
*   Instead of one agent writing everything sequentially, Aeve generates a plan, breaks it down into concurrent workers, and coordinates them.
*   Communication is handled via a **Blackboard** pattern using data contracts (`depends_on` and `provides`).
*   The DAG is primarily triggered for "greenfield" projects (new apps, games, tools).
*   **Live Background Blackboard Monitor:** Aeve employs an active concurrency control system. A background daemon `blackboard_monitor` runs alongside the DAG loop. When agents call `aeve_edit`, they register an intent lock in `_LIVE_BLACKBOARD_VAR` (specifying file and line ranges). If the daemon detects overlapping edit ranges in the same file across concurrent agents, it **cancels the losing agent's task mid-flight** (`asyncio.CancelledError`). The agent's ReAct loop catches this, reads the `OVERLAP_ERROR`, injects it as a system prompt, and seamlessly re-enters the generation loop to find an alternative approach without losing history.

## 4. Recent Fixes & Active Patches (Aug 2026)

**1. DAG System Forcing (Hot-Patched)**
*   *Issue:* The user noticed the DAG system and planning gate were being bypassed for prompts like *"make a 2d chess full workable and smooth."*
*   *Root Cause:* `triage.py` relies on specific nouns (`app`, `game`, `script`) to trigger greenfield logic. "chess" wasn't recognized, so it degraded to single-shot inline editing.
*   *Current State:* **`core.py` and `planner.py` have been temporarily hot-patched** to unconditionally force `_is_build = True`, `_fix_inline = False`, and `wants_plan = True`. This forces the DAG system to run for testing. Future agents should clean this up by adding better heuristic nouns instead of hardcoding `True`.

**2. TradeOff Matrix Pipeline Crash**
*   *Issue:* `Error: Pipeline failed ?" 'NoneType' object has no attribute 'choices'` when trying to use `deepinfra/zai-org/GLM-5.2`.
*   *Root Cause:* `litellm` occasionally returned `None` due to deepinfra API chunking behavior when `drop_params=True` was set. The `instructor` library crashed trying to parse this `None` object.
*   *Fix:* `tradeoff.py` was updated to explicitly catch `InstructorRetryException` and the `NoneType` error string in `is_format_error`. If it fails completely, it now safely returns a default `TradeOffMatrix(tradeoffs=[])` instead of bubbling the crash to `core.py`.

**3. Asyncio Semaphore Loop Bug**
*   *Issue:* `RuntimeError: Task attached to a different loop`.
*   *Fix:* `thinking/llm.py` was patched so `_get_inference_lock()` tracks `_SEMA_LOOP = asyncio.get_running_loop()` and dynamically recreates the lock if the event loop changes between calls.

**4. Tree-Sitter Performance**
*   *Issue:* `c2e_web.py` was taking too long (40+ seconds) parsing files.
*   *Fix:* A heavy caching mechanism (`_TS_CACHE`) was wired into `polyglot_func_map` to avoid redundant AST rebuilds.

**5. Live Blackboard & Concurrency Overlap Algorithm**
*   *Issue:* Concurrent DAG workers editing the same file could overwrite each other or lock up sequentially without feedback.
*   *Fix:* Implemented a live background monitor in `thinking/executor.py`. 
    *   Added `_LIVE_BLACKBOARD_VAR` to track agent intents (`aeve_edit`).
    *   Spawned `blackboard_monitor()` daemon inside `_execute_invoke_subagent` to poll for line-level overlaps every 0.5s.
    *   Added mid-flight cancellation: `b_task.cancel(msg="OVERLAP_ERROR...")`.
    *   Wrapped the `run_subagent` ReAct worker execution in a `try...except asyncio.CancelledError` inside a `while True` loop.
    *   Patched `thinking/output_orchestrator.py:process_execution` to accept `resume_messages` so interrupted agents can resume generation without resetting their history.

## 5. Environment & Model Info
*   **LLM Setup:** Uses `litellm` and `instructor` (v1.15.4 / v1.96.2).
*   **Router / Primary Model:** Primarily uses Deepinfra (`deepinfra/zai-org/GLM-5.2` and `DeepSeek-V4-Flash`).
*   **API Keys:** Passed securely, but relies on properly loaded environment variables (e.g., `DEEPINFRA_API_KEY`).
