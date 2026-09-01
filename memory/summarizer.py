"""
Turning a finished turn into a memory record worth retrieving.

The record this replaces was:

    summary = f"Task: {task} | Decision: {decision_summary}"
    tags    = [w for w in task.split() if len(w) > 4 and w not in STOPWORDS]

Three things were wrong with it, and they compounded.

1. **It was query-shaped, not content-shaped.** The embedded text was the
   user's own words plus words extracted from the user's own words. Retrieval
   then matched "a question that sounded like this one" instead of "the
   information that answers this one".

2. **Every document shared a prefix.** `Task: ` and `| Decision:` appeared in
   every single row. Constant tokens in every document pull the vectors toward
   a common centroid, which compresses the similarity range until the ranking
   is close to arbitrary. `Task` was also the highest-frequency term in the
   corpus and appears in a great many user queries.

3. **Nothing was summarised.** `raw_content` held the execution phase's closing
   prose, so the record was two summaries and no source material.

The model call here is small and cheap, and it is on the *write* path - it runs
once per completed task, never during retrieval. If it fails we fall back to an
extractive summary, which is worse but is still content-shaped and still has no
constant prefix.
"""
from __future__ import annotations

import json
import re
from typing import Dict, List, Optional, Tuple

from memory.logger import get_logger

logger = get_logger(__name__)

MAX_TRANSCRIPT_CHARS = 12000
MAX_TAGS = 8

_PROMPT = """\
You are indexing a completed software task so it can be found again later by
semantic search.

Write a summary describing WHAT WAS DONE and WHAT CHANGED - files touched,
functions or symbols involved, decisions taken, problems hit. Someone searching
months later will describe the *code or the problem*, not the sentence the user
originally typed, so write in those terms.

Rules:
- Do not begin with "Task:", "The user", "This task", or any fixed preamble.
- Name concrete things: file names, symbol names, error strings, libraries.
- 2-4 sentences.
- Tags are lowercase keywords someone might search for: components, filenames,
  technologies, error names. Not generic verbs like "create" or "update".
- Memory Linking: If the task is a continuation (like "try again", "continue"), or if the agent relies on past memories (e.g. from semantic search "Memory Context Block #ID" or the fetch_memory tool), extract their integer IDs and include them in the "links" array. Make the graph highly connected!

Return ONLY JSON of the form:
{"summary": "...", "tags": ["...", "..."], "links": [12, 42]}

--- TASK AS THE USER PHRASED IT ---
%(task)s

--- WHAT THE AGENT DECIDED ---
%(decision)s

--- WHAT ACTUALLY HAPPENED ---
%(transcript)s
"""


def _extractive_fallback(task: str, decision: str,
                         transcript: str) -> Tuple[str, List[str]]:
    """
    Deterministic fallback. Still content-first and still prefix-free.

    Prefers the transcript over the task, because the transcript describes the
    work and the task describes the request.
    """
    body = (transcript or decision or task or "").strip()
    # the execution phase appends a "TAGS: a, b, c" line for the indexer; it is
    # metadata, not prose, and reads badly inside a summary
    body = re.sub(r"\n?\s*TAGS:\s*.+$", "", body, flags=re.IGNORECASE).strip()
    sentences = re.split(r"(?<=[.!?])\s+", body)
    summary = " ".join(s for s in sentences[:3] if s).strip()[:600]
    if not summary:
        summary = (task or "").strip()[:600]

    # identifiers and file names carry far more retrieval signal than prose
    idents = re.findall(r"\b[a-zA-Z_][a-zA-Z0-9_]{3,}\.[a-zA-Z0-9]{1,4}\b"
                        r"|\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b"
                        r"|\b[A-Z][a-z]+(?:[A-Z][a-z]+)+\b", body)
    seen, tags = set(), []
    for tok in idents:
        t = tok.lower()
        if t not in seen:
            seen.add(t)
            tags.append(t)
        if len(tags) >= MAX_TAGS:
            break
    return summary, tags


async def summarize_turn(task: str, decision: str, transcript: str,
                         model: Optional[str] = None,
                         budget=None) -> Dict[str, object]:
    """
    -> {"summary": str, "tags": [str], "generated": bool}

    Never raises. A memory with a mediocre summary beats no memory at all, and
    this runs after the user's task has already succeeded.
    """
    task = (task or "").strip()
    decision = (decision or "").strip()
    transcript = (transcript or "").strip()[:MAX_TRANSCRIPT_CHARS]

    if not model:
        summary, tags = _extractive_fallback(task, decision, transcript)
        return {"summary": summary, "tags": tags, "links": [], "generated": False}

    try:
        from thinking.llm import acompletion
        resp = await acompletion(
            model,
            messages=[{"role": "user", "content": _PROMPT % {
                "task": task or "(none)",
                "decision": decision or "(none)",
                "transcript": transcript or "(none)"}}],
            temperature=0.0,
        )
        if budget is not None:
            # small, but it runs on every completed task and the user asked for
            # a total that means "everything". Billed to "saving" so its tokens
            # land in the same footer row as the wall time it sits inside —
            # previously it showed up as a zero-second "memory" row while the
            # actual seconds hid in "other".
            try:
                budget.record(model, resp, phase="saving")
            except Exception:
                pass
        content = (resp.choices[0].message.content or "").strip()
        for fence in ("```json", "```"):
            if content.startswith(fence):
                content = content[len(fence):]
        content = content.rstrip("`").strip()
        data = json.loads(content)
        summary = (data.get("summary") or "").strip()
        tags = [str(t).strip().lower() for t in (data.get("tags") or [])
                if str(t).strip()]
        if not summary:
            raise ValueError("model returned an empty summary")
        return {"summary": summary[:2000], "tags": tags[:MAX_TAGS],
                "generated": True}
    except Exception as e:
        logger.warning(f"Memory summariser failed ({e}); using extractive fallback.")
        summary, tags = _extractive_fallback(task, decision, transcript)
        return {"summary": summary, "tags": tags, "links": [], "generated": False}
