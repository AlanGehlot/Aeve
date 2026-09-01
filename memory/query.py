"""
Turning what the user said into something worth searching for.

The retrieval query uses the fast router model to perform query expansion.
If the user says "try again", the LLM rewrites this into a concrete search
query based on the conversation history, such as "retry Memory #42" or a
descriptive string, ensuring the cross-encoder and semantic rankers actually
find the correct memory.
"""
from __future__ import annotations

import json
from typing import Dict, List, Optional
from memory.logger import get_logger

logger = get_logger(__name__)

MAX_QUERY_CHARS = 500

_EXPANSION_SYSTEM = """\
You are Aeve's Memory Query Expander.
Your job is to rewrite the user's latest prompt into a high-signal search query to find relevant past memories.

## Memory Structure & Goal
You are generating a query that will be used by:
1. FAISS Vector Database (Semantic search)
2. FTS5 SQLite (Full-text keyword search)
3. An extremely strict LLM Selector (Negative filter)

The memory store contains discrete summaries of past actions and decisions. Your query must accurately reflect the specific domain, filenames, or entities the user wants to retrieve.

## CRITICAL RULES (ANTI-HALLUCINATION)
1. DO NOT INVENT CONTEXT: You must ONLY use nouns, verbs, and entities that actually appear in the provided "Recent conversation" or "Recent Database Tags".
2. DO NOT HALLUCINATE SYNONYMS OR THEMES: If the user says "Queen" and the context says "Carrom", do NOT infer "Battleship" or "Ship". Stick strictly to the literal vocabulary used in the context.
3. PRIORITY TO RECENT CONTEXT: Give the highest weight to the most recent messages in the conversation history when resolving ambiguous words (like "that bug" or "it").

## Instructions
1. If the user's prompt is standalone and descriptive, return it unchanged.
2. If the user's prompt refers to a previous task implicitly (e.g. "try again" or "fix that bug"), use the provided 'Recent conversation' and 'Recent Database Tags' to figure out what they mean. Rewrite it into a clear natural language request that includes specific nouns/verbs from the context.
3. If you can infer which memory they are referring to, explicitly embed the sequence ID naturally in the sentence.
4. If the user's prompt is completely ambiguous and there is NOT enough context to figure out what they mean, you must request clarification.
5. Do NOT output markdown, markdown codeblocks, or conversational text. Output raw JSON.

## Output Format
Your output MUST be exactly this JSON schema:
{"expanded_query": "the rewritten query using STRICTLY context vocabulary"}
OR if clarification is absolutely required:
{"clarify": "Your question to the user asking them what they mean"}

## Examples
User: "try again" (Context reveals they were working on tetris)
Output: {"expanded_query": "retry the previous attempt to build the tetris grid"}

User: "do it for login.py"
Output: {"expanded_query": "apply the same authentication fix to login.py"}
"""


async def build_retrieval_query(task: str,
                                history: Optional[List[Dict[str, str]]] = None,
                                model: Optional[str] = None,
                                budget=None,
                                max_chars: int = MAX_QUERY_CHARS,
                                recent_tags: str = "") -> str:
    """
    The text to actually search long-term memory with.
    Uses LLM query expansion to ensure referring expressions like "try again"
    carry actual semantic weight.
    """
    task = (task or "").strip()
    if not task:
        return ""
    if not model:
        return task[:max_chars]

    recent = ""
    # We pass up to 10 recent messages and use a very generous 2000 char limit
    # to avoid chopping off crucial context while protecting against huge logs.
    for msg in (history or [])[-10:]:
        role = msg.get("role", "")
        content = (msg.get("content") or "")[:2000].replace("\n", " ")
        recent += f"{role}: {content}\n"
    
    # Prompt Caching Optimization: Put system rules and examples at the top (left).
    messages = [
        {"role": "system", "content": _EXPANSION_SYSTEM},
        {"role": "user", "content": f"Recent conversation:\n{recent or '(none)'}\n\nRecent Database Tags:\n{recent_tags or '(none)'}\n\nLatest prompt: {task}"}
    ]

    try:
        from thinking.llm import acompletion
    except ImportError:
        return task[:max_chars]

    raw = ""
    # Self-correction loop
    for attempt in range(2):
        try:
            resp = await acompletion(
                model,
                messages=messages,
                temperature=0.0,
                max_tokens=50
            )
            if budget is not None:
                try:
                    budget.record(model, resp, phase="memory")
                except Exception:
                    pass
            
            raw = (resp.choices[0].message.content or "").strip()
            
            # Remove markdown backticks if present
            clean_raw = raw
            if clean_raw.startswith("```json"):
                clean_raw = clean_raw[7:]
            if clean_raw.startswith("```"):
                clean_raw = clean_raw[3:]
            if clean_raw.endswith("```"):
                clean_raw = clean_raw[:-3]
            clean_raw = clean_raw.strip()

            parsed = json.loads(clean_raw)
            if "clarify" in parsed:
                return f"CLARIFY_REQUEST: {parsed['clarify']}"
            expanded = parsed.get("expanded_query", task)
            
            # We no longer log "Retrieval query expanded" here, we let the caller do it if it changed
            return expanded[:max_chars]
            
        except json.JSONDecodeError as e:
            logger.warning(f"Query expansion format error (attempt {attempt+1}): {e}")
            messages.append({"role": "assistant", "content": raw})
            messages.append({"role": "user", "content": "Format error: You must return strictly valid JSON matching the schema. Do not include markdown codeblocks."})
        except Exception as e:
            logger.warning(f"Query expansion failed ({e}); falling back to raw task.")
            return task[:max_chars]

    return task[:max_chars]
