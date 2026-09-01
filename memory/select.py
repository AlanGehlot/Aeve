"""
Memory retrieval by direct selection.

The shipped pipeline is a three-stage funnel: dense (FAISS) + sparse (FTS5)
fused with RRF, then a cross-encoder that filters and decides, then — only when
the cross-encoder is unsure — a cheap LLM that reads the surviving summaries and
picks. That is the textbook design for a large corpus, and it is the wrong shape
for this one, for a reason that is easy to miss:

    **stage 3 can only choose from what stage 1 recalled.**

So the retriever, not the selector, sets the accuracy ceiling. Measured on a
107-memory corpus with 35 queries (see bench_memory_eval.py), FTS5 alone gets
recall@20 = 89%, and the 11% it misses are absent from the candidate pool
entirely — not ranked low, *absent* — so no selector, however good, can recover
them. Adding a dense retriever can at best close that gap to 100%.

But at this corpus size the whole corpus is 3,486 tokens. Handing every summary
to a cheap model reaches that same 100% by construction, for about $0.0003 a
query, with no embedding model, no FAISS index, no cross-encoder, no 90MB cold
start, and none of the index-locking and model-invalidation failure modes that
come with them. Retrieval below this size cannot gain recall; it can only lose
some.

So this module does the obvious thing, sized to the corpus:

    n <= full_scan_max   every summary goes to the model. Recall cannot miss.
    n >  full_scan_max   FTS5 bm25 narrows to prefilter_k first, then the model.

The crossover is a config number, not a belief. Raise it until the prompt gets
uncomfortable; the projection table in bench_memory_eval.py prices each size.

Failure direction: if the model is unavailable or answers with nothing usable,
this degrades to FTS5's own ranking rather than to silence — a keyword hit is a
worse answer than a judged one, but it is much better than an empty context that
the agent reads as "no prior work exists".
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Dict, List, Optional

from memory.doc import EMBED_EXCERPT_CHARS, build_selector_line
from memory.logger import get_logger

logger = get_logger(__name__)

#: Warn only once per process that semantic recall was asked for but the embedder
#: is missing -- otherwise every large-corpus query would repeat it.
_WARNED_NO_SEMANTIC = False

#: Corpus size at or below which retrieval is skipped entirely.
#: 800 summaries is roughly 26k tokens — comfortable for any modern cheap model,
#: and far larger than a single project accumulates in normal use.
DEFAULT_FULL_SCAN_MAX = 800

#: When the corpus is bigger, how many FTS5 candidates to hand the model.
#: Generous on purpose: this prefilter is the only place recall can be lost,
#: so it should be the widest net the prompt can afford.
DEFAULT_PREFILTER_K = 150

_SELECT_PROMPT = """\
You are selecting which past work is relevant to a new request.

REQUEST: {query}

PAST WORK (id [date]: what was done):
{blocks}
{chronology}
Return ONLY a JSON array of the ids that would genuinely help with the request \
- work on the same code, the same bug, or a decision that constrains this one. \
The [date] on each item is when that work happened: use it for questions about \
order or time ("the first / earliest / original", "the latest / most recent", \
"what we did before / earlier", "yesterday", "last week"). \
Prefer few: 0 to {top_k} ids. An irrelevant memory is worse than none, because \
it will be read as context that matters. If nothing is relevant return [].

JSON array:"""

#: Words that make a request about WHEN or in what ORDER, not just about what.
#: When one is present the selector also gets an explicit oldest→newest ordering
#: of the candidate ids, so "the first bug" / "the most recent fix" / "the thing
#: we did before" resolve to a position rather than to keyword overlap (which has
#: no notion of order at all).
_TEMPORAL_RE = re.compile(
    r"\b(first|earliest|oldest|original|initial(?:ly)?|"
    r"latest|most recent|newest|last|previous(?:ly)?|earlier|"
    r"before|after|since|recent(?:ly)?|prior|ago|yesterday|today|"
    r"began|start(?:ed)?|then)\b", re.I)


def _is_temporal(query: str) -> bool:
    return bool(_TEMPORAL_RE.search(query or ""))


def _chronology_line(candidates: List[Dict[str, Any]]) -> str:
    """Explicit oldest→newest id ordering — the ordinal handle keyword search
    cannot provide. Empty string unless there are at least two to order."""
    dated = [c for c in candidates if c.get("created_at") is not None]
    if len(dated) < 2:
        return ""
    ordered = sorted(dated, key=lambda c: c["created_at"])
    ids = ", ".join(str(c["id"]) for c in ordered)
    return ("\nORDER (oldest first, newest last): " + ids +
            "\nUse this to answer first/earliest vs latest/most-recent.\n")


def _parse_ids(text: str, valid: set, top_k: int) -> Optional[List[int]]:
    """
    Pull an id list out of the model's reply.

    Tolerant on purpose: cheap models fence their JSON, prepend "Answer:", or
    return a bare list of numbers. Anything not in `valid` is dropped, so a
    hallucinated id cannot reach the context builder.
    """
    if not text:
        return None
    body = text.strip()
    if "```" in body:
        body = re.sub(r"^.*?```(?:json)?", "", body, flags=re.S)
        body = body.split("```")[0]
    match = re.search(r"\[.*?\]", body, re.S)
    if match:
        try:
            parsed = json.loads(match.group(0))
            if isinstance(parsed, list):
                out = [int(i) for i in parsed
                       if isinstance(i, (int, float, str)) and str(i).strip()
                       and str(i).strip().lstrip("-").isdigit()]
                return [i for i in out if i in valid][:top_k]
            return None
        except (ValueError, TypeError):
            pass
    # last resort: bare integers, but only if the reply is short enough that
    # they are plausibly the answer rather than prose containing numbers
    if len(body) <= 120:
        nums = [int(n) for n in re.findall(r"\b\d+\b", body)]
        picked = [n for n in nums if n in valid][:top_k]
        if picked:
            return picked
    return None


def _rrf(*orders: List[int], k: int = 60,
         limit: Optional[int] = None) -> List[int]:
    """Reciprocal-rank-fuse several id orderings into one. A memory ranked high by EITHER
    the keyword net or the meaning net rises; agreement between them compounds. k=60 is the
    conventional RRF constant, matching pipeline._recall so both fusions behave the same.
    Fusing a single non-empty order with empty ones returns that order unchanged, so the
    default (semantic off / unavailable) path is identical to plain FTS."""
    score: Dict[int, float] = {}
    for order in orders:
        for rank, cid in enumerate(order):
            score[cid] = score.get(cid, 0.0) + 1.0 / (k + rank + 1)
    fused = [cid for cid, _ in sorted(score.items(), key=lambda x: -x[1])]
    return fused[:limit] if limit else fused


async def select_memories(store, query: str, top_k: int = 5,
                          project_id: Optional[str] = None,
                          exclude_conversation_id: Optional[str] = None,
                          model: Optional[str] = None,
                          budget: Any = None,
                          full_scan_max: int = DEFAULT_FULL_SCAN_MAX,
                          prefilter_k: int = DEFAULT_PREFILTER_K,
                          semantic: bool = False,
                          semantic_model: Optional[str] = None,
                          semantic_cache_path: Optional[str] = None,
                          exclude_conversation_after: Optional[float] = None
                          ) -> List[int]:
    """Ranked memory ids for a query. One model call, or none.

    `exclude_conversation_after` narrows the current-conversation exclusion to a
    time window (see sqlite_store.list_summaries): the conversation's older,
    already-elided memories stay reachable while its still-verbatim recent ones
    are skipped. None keeps the old whole-conversation exclusion.
    """
    loop = asyncio.get_running_loop()

    # An empty corpus is one cheap COUNT; everything below it is wasted work.
    total = await loop.run_in_executor(None, store.count)
    if not total:
        return []

    fts_order: List[int] = []
    if total <= full_scan_max:
        candidates = await loop.run_in_executor(
            None, lambda: store.list_summaries(
                project_id=project_id,
                exclude_conversation_id=exclude_conversation_id,
                exclude_conversation_after=exclude_conversation_after))
        mode = f"full scan of {len(candidates)}"
    else:
        hits = await loop.run_in_executor(
            None, lambda: store.search_fts(
                query, top_k=prefilter_k, project_id=project_id,
                exclude_conversation_id=exclude_conversation_id,
                exclude_conversation_after=exclude_conversation_after))
        fts_order = [cid for cid, _ in hits]

        # A meaning net beside the keyword one. This branch's FTS5 prefilter is the ONE place
        # memory recall can be lost — a vibe query that shares no words with its answer is
        # dropped before the model ever sees it. So rank the FULL scoped corpus semantically
        # and fuse it with FTS5; the union (still capped at prefilter_k) goes to the LLM
        # selector, which STILL decides. Off unless `semantic` AND the embedder imports, so the
        # default path stays byte-for-byte FTS. Small corpora never reach here at all.
        sem_order: List[int] = []
        scoped: Optional[List[Dict[str, Any]]] = None
        if semantic:
            try:
                from memory import semantic_prefilter
                if not semantic_prefilter.available():
                    # FTS5 is now the SOLE recall net over a large corpus, so any
                    # memory sharing no keyword with the query is unreachable.
                    # Say so once instead of degrading silently.
                    global _WARNED_NO_SEMANTIC
                    if not _WARNED_NO_SEMANTIC:
                        _WARNED_NO_SEMANTIC = True
                        logger.warning(
                            "Memory semantic prefilter requested but the embedder "
                            "(sentence-transformers/numpy) is unavailable; recall over "
                            "this %d-memory corpus is FTS5 keyword-only, so memories "
                            "that share no keyword with a query cannot be recalled. "
                            "Install the embedder, or lower memory_full_scan_max so the "
                            "whole corpus still reaches the selector.", total)
                if semantic_prefilter.available():
                    # WITH the body, unlike every other list_summaries call here.
                    # This ranking is about to be RRF-fused with an FTS5 ranking
                    # computed over summary + tags + raw_content, and RRF assumes
                    # both inputs rank the same corpus. Embedding summary + tags
                    # alone made the meaning net structurally blind to what a
                    # memory actually contained, so the two halves scored
                    # different documents and fusion averaged the mismatch
                    # instead of correcting it. Bounded to EMBED_EXCERPT_CHARS
                    # per row in SQL (memory/doc.py owns the number), so the
                    # extra transfer is capped rather than "the whole corpus".
                    scoped = await loop.run_in_executor(
                        None, lambda: store.list_summaries(
                            project_id=project_id,
                            exclude_conversation_id=exclude_conversation_id,
                            exclude_conversation_after=exclude_conversation_after,
                            raw_chars=EMBED_EXCERPT_CHARS))
                    sem_order = await loop.run_in_executor(
                        None, lambda: semantic_prefilter.rank(
                            scoped, query, model_name=semantic_model,
                            cache_path=semantic_cache_path, limit=prefilter_k)) or []
            except Exception as e:
                logger.warning(f"Memory semantic prefilter skipped: {e}")
                sem_order = []

        fused = _rrf(fts_order, sem_order, limit=prefilter_k)
        if not fused:
            # No keyword AND no semantic overlap. Fall back to the most recent memories in
            # scope: "what were we just doing" is the commonest intent behind a vague query.
            candidates = await loop.run_in_executor(
                None, lambda: store.list_summaries(
                    project_id=project_id,
                    exclude_conversation_id=exclude_conversation_id,
                    limit=prefilter_k,
                    exclude_conversation_after=exclude_conversation_after))
            fts_order = []
            mode = f"no FTS/semantic hits; newest {len(candidates)}"
        else:
            if scoped is not None:
                # reuse the full-corpus fetch the semantic net already did — no second query
                by_id = {c["id"]: c for c in scoped}
                candidates = [by_id[i] for i in fused if i in by_id]
            else:
                candidates = await loop.run_in_executor(
                    None, lambda: store.list_summaries(
                        project_id=project_id,
                        exclude_conversation_id=exclude_conversation_id,
                        ids=fused,
                        exclude_conversation_after=exclude_conversation_after))
                order = {cid: i for i, cid in enumerate(fused)}
                candidates.sort(key=lambda e: order.get(e["id"], 10 ** 6))
            fts_order = fused          # so _degrade falls back to the fused order, not keyword-only
            mode = (f"FTS+semantic prefilter {len(candidates)}/{total}"
                    if sem_order else f"FTS prefilter {len(candidates)}/{total}")

    if not candidates:
        return []

    def _degrade(why: str) -> List[int]:
        logger.info(f"Memory selection degraded to ranking order ({why}).")
        return (fts_order or [c["id"] for c in candidates])[:top_k]

    if not model:
        return _degrade("no model configured")

    blocks = "\n".join(build_selector_line(c) for c in candidates)
    # Only spend the ordering line when the request is actually about time or
    # order; a relevance query does not need it and the blocks already carry
    # dates.
    chronology = _chronology_line(candidates) if _is_temporal(query) else ""
    prompt = _SELECT_PROMPT.format(query=query, blocks=blocks, top_k=top_k,
                                   chronology=chronology)

    try:
        from thinking.llm import acompletion
        resp = await acompletion(
            model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.0, max_tokens=64)
        if budget is not None:
            try:
                budget.record(model, resp, phase="memory")
            except Exception:
                pass
        content = resp.choices[0].message.content or ""
    except Exception as e:
        return _degrade(f"selector call failed: {e}")

    valid = {c["id"] for c in candidates}
    chosen = _parse_ids(content, valid, top_k)
    if chosen is None:
        return _degrade(f"unparseable selector reply {content[:60]!r}")

    logger.info(f"Memory: {mode} -> selector kept {len(chosen)} of "
                f"{len(candidates)}.")
    return chosen
