# Aeve Flow Architecture Guide

This guide exists because Aeve Flow (`aeve_flow`) is highly complex and operates as a standalone package completely distinct from `aeve_graph` (the symbol indexer). 

## 1. What is Aeve Flow?
Aeve Flow is an **intelligent, deterministic code auto-fixer and code generator** that operates via a **Code Property Graph (CPG)**. 
Instead of trusting the LLM to blindly guess line numbers or string replacements, `aeve_flow` verifies everything against a live graph of the code (Python AST or Tree-sitter for other languages). 

## 2. The 3-Model Flow (How It Actually Works)

Aeve Flow isn't just a static tool—it is an orchestration pipeline that uses BOTH a Big LLM and a Small LLM (like your local Qwen 2.5 1.5B). 

**The Pipeline:**
1. **Agent Tool Call:** The big agent (Aeve) decides to fix a file. It calls the `aeve_flow` tool by passing the `file` and a highly structured JSON `intent`.
2. **Intent & Expectations:** The `intent` contains `expectations`. An expectation is a rule that says *"Find this specific branch (`match`), and expect it to have this exact value (`expect`)"*. 
3. **Graph Overlay (The Magic):** `aeve_flow` builds the Code Property Graph (CPG) of the file and overlays the `intent` onto it using `overlap.py`.
4. **Divergence Detection:** It checks if the code currently violates the expectation. If it does, it categorizes the bug:
   - `VALUE_DIVERGENCE`: The construct exists, but the value/logic is wrong. 
   - `MISSING`: The required structure doesn't even exist yet.
   - `UNCHECKABLE`: Needs runtime verification (out of scope for static graph).
5. **The Big LLM (Planner):** If there are divergences, `aeve_flow` sends the raw mismatches to a "Big LLM" (the planner role). The Big LLM breaks down the fix into tiny, deterministic bounded tasks (e.g., *"At line 12, change the right operand to 0"*). 
6. **The Small LLM (Local Qwen 2.5 1.5B):** The tiny tasks are handed to the small, fast local LLM (defined in `llm.py`). The small LLM only has one job: safely write the exact, small code snippet for that single spot.
7. **Safe Apply:** `aeve_flow` takes the small LLM's snippet and deterministically injects it into the AST (`safe_apply.py`). It never corrupts the file. If anything fails, it falls back to the normal agent.

## 3. Why Did The Agent Ignore It Before?

The agent wasn't using `aeve_flow` because **the tool schema (`aeve_flow.json`) did not exist in the `tools_json/` directory!** 

Even though the engine had `_execute_aeve_flow` in `aeve_bridge.py`, the AI itself was blind to it because the orchestrator only exposes tools that have a JSON schema. 

**What I fixed today:**
1. Created `tools_json/aeve_flow.json` containing the massive schema for the `intent` and `expectations` fields (extracted from `intent_tool.schema.json`).
2. Added explicit instructions back into `prompts.py` and `prompts_patched.py` telling the agent that it now has `aeve_flow` available to fix structural/logic bugs automatically.

## 4. Key Files to Remember

- `aeve_flow/cpg.py`: The Python AST graph generator.
- `aeve_flow/cpg_ts.py`: The Tree-sitter graph generator for 70+ languages.
- `aeve_flow/overlap.py`: The engine that compares the JSON intent against the graph.
- `aeve_flow/adapter.py`: Contains `try_localize_and_fix`, which is the main entry point called by the agent.
- `aeve_flow/llm.py`: Handles the communication between the Big LLM (task breakdown) and the Small LLM (code generation).
- `thinking/tools_json/aeve_flow.json`: The bridge that actually lets the AI agent use this entire pipeline natively!
