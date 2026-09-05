"""
Memory retrieval.

Three stages, but the third one is now a fallback rather than a toll booth:

  Stage 1  hybrid recall  - FAISS dense + SQLite FTS5 sparse, fused with RRF
  Stage 2  cross-encoder  - scores every candidate and DECIDES. It filters to
                            top_k and reports whether it is confident.
  Stage 3  LLM selector   - only runs when stage 2 is not confident (top score
                            below threshold, or no clear gap at the cut-off) or
                            when the cross-encoder is unavailable.

Previously stage 2 took 10 candidates and passed all 10 through, so it filtered
nothing and its ordering was then discarded by stage 3 - it changed the output
only when stage 3 threw. Now it is load-bearing, and stage 3 costs a round trip
only on genuinely ambiguous queries.

All blocking CPU work (embedding, cross-encoder inference, index rebuilds) is
pushed to a thread so it cannot stall the event loop in the FastAPI server.
"""
import asyncio
import json
import os
from typing import List, Dict, Optional, Tuple

import litellm

from memory.doc import build_embed_doc
from memory.sqlite_store import SQLiteStore
from memory.vector_search import VectorSearcher
from memory.reranker import Reranker, DEFAULT_FLOOR, DEFAULT_CONFIDENT, DEFAULT_MARGIN
from memory.logger import get_logger
from config import ModelConfig, DEFAULT_CONFIG

logger = get_logger(__name__)


_UNSET = object()   # "argument not provided", distinct from an explicit None


class MemoryPipeline:
    def __init__(self, store: SQLiteStore, config: ModelConfig = DEFAULT_CONFIG,
                 index_path=_UNSET):
        self.store = store
        self.config = config
        self.vector_search = VectorSearcher(model_name=config.vector_model)
        # lazy: constructing a pipeline must not download/load a 90MB model
        self.reranker = Reranker(model_name=config.reranker_model, lazy=True)
        self._needs_reindex = True
        # `index_path=None` now genuinely DISABLES persistence (the benchmark
        # passes it precisely to avoid touching disk; the old `or` still derived
        # a path from the store, so runner N loaded runner 1's `.faiss`).
        if index_path is _UNSET:
            self.index_path = (str(store.filepath) + ".faiss"
                               if getattr(store, "filepath", None) else None)
        else:
            self.index_path = index_path
        import threading
        self._index_lock = threading.RLock()
        self.floor = getattr(config, "rerank_floor", DEFAULT_FLOOR)
        self.confident = getattr(config, "rerank_confident", DEFAULT_CONFIDENT)
        self.margin = getattr(config, "rerank_margin", DEFAULT_MARGIN)
        #: how much newer memories are favoured when scores are close (0 = off)
        self.recency_weight = getattr(config, "memory_recency_weight", 0.25)
        #: "select" - one cheap model call over summaries (default; see
        #: memory/select.py for why, and bench_memory_eval.py for the numbers)
        #: "vector" - the original FAISS + cross-encoder + RRF funnel
        self.retrieval_mode = getattr(config, "memory_retrieval", "select")
        #: run the cross-encoder in "vector" mode? Off by default — see
        #: config.ModelConfig.memory_rerank for the measurements.
        self.use_rerank = getattr(config, "memory_rerank", False)

    def _rank(self, pool, pool_entries, query, top_k):
        """
        Stage 2, or the decision to skip it.

        Returns (ranked, selected, confident) with the same meaning the
        cross-encoder path has, so both feed stage 3 identically. With the
        reranker off, stage 1's fused order IS the ranking and the selector
        always gets the final say — which is the configuration that measured
        best (100% recall@20 into the selector, at ~1/145th the latency).
        """
        if not self.use_rerank:
            # stage 1's fused order IS the ranking; still honour recency here so
            # `memory_recency_weight` is not silently inert in the default mode
            ranked = self._apply_recency(list(pool))
            return ranked, [cid for cid, _ in ranked[:top_k]], False
        ranked = self.reranker.rerank(query, pool, pool_entries)
        ranked = self._apply_recency(ranked)
        selected, confident, reason = Reranker.decide(
            ranked, top_k, self.floor, self.confident, self.margin)
        logger.info(f"Stage 2: {reason}")
        return ranked, selected, confident

    def _selector_model(self) -> Optional[str]:
        return (getattr(self.config, "router_model", None)
                or getattr(self.config, "thinking_model", None))

    def _semantic_model(self) -> str:
        try:
            from config import resolve_semantic_model
            return resolve_semantic_model(self.config)
        except Exception:                       # never let model resolution break retrieval
            return (getattr(self.config, "memory_semantic_model", "") or
                    getattr(self.config, "vector_model", "all-MiniLM-L6-v2"))

    def _semantic_cache_path(self) -> Optional[str]:
        """Where the prefilter caches its summary vectors — next to the memory db, tagged
        with the model so switching embedders re-embeds instead of loading a foreign space.
        None (no persistence) when the store is file-less, e.g. the benchmark."""
        fp = getattr(self.store, "filepath", None)
        if not fp:
            return None
        slug = "".join(c if c.isalnum() else "-" for c in self._semantic_model())
        return f"{fp}.memsem.{slug}.npz"

    async def _select(self, query: str, top_k: int,
                      project_id: Optional[str],
                      exclude_conversation_id: Optional[str],
                      budget=None,
                      exclude_conversation_after: Optional[float] = None) -> List[int]:
        from memory.select import select_memories
        return await select_memories(
            self.store, query, top_k=top_k, project_id=project_id,
            exclude_conversation_id=exclude_conversation_id,
            model=self._selector_model(), budget=budget,
            full_scan_max=getattr(self.config, "memory_full_scan_max", 800),
            prefilter_k=getattr(self.config, "memory_prefilter_k", 150),
            semantic=getattr(self.config, "memory_semantic_prefilter", True),
            semantic_model=self._semantic_model(),
            semantic_cache_path=self._semantic_cache_path(),
            exclude_conversation_after=exclude_conversation_after)

    # ------------------------------------------------------------------ index
    def _reindex_all(self):
        """
        Rebuild the FAISS index, preferring a saved one.

        A loaded index is checked against the SQLite row count. Self-consistency
        (ntotal == len(ids)) is NOT enough: a truncated index of size 1 is
        perfectly self-consistent and would validate forever.
        """
        row_count = self.store.count() if hasattr(self.store, "count") else None
        if self.index_path and self.vector_search.load(self.index_path):
            loaded = int(self.vector_search.index.ntotal) if self.vector_search.index else 0
            # EXACT match, not `>=`: an index holding MORE vectors than there
            # are rows (a delete that bypassed forget() left a ghost behind)
            # used to validate as healthy forever. Any mismatch rebuilds.
            if row_count is None or loaded == row_count:
                self._needs_reindex = False
                return
            logger.warning(f"Saved index holds {loaded} vectors but SQLite has "
                           f"{row_count} entries; rebuilding.")

        entries = self.store.get_all_summaries_and_tags()
        self.vector_search.index_data(entries)

        # write generated embeddings back, so losing the .faiss file never means
        # re-encoding the whole history again
        generated = getattr(self.vector_search, "generated", None)
        if generated and hasattr(self.store, "set_embeddings"):
            try:
                # tag them with the model so a later vector_model swap re-encodes
                n = self.store.set_embeddings(generated, model=self.config.vector_model)
                if n:
                    logger.info(f"Persisted {n} generated embedding(s) to SQLite.")
            except Exception as e:
                logger.warning(f"Could not persist generated embeddings: {e}")

        if self.index_path:
            self.vector_search.save(self.index_path)
        self._needs_reindex = False

    def _ensure_index(self):
        """
        Load or rebuild before ANY incremental append.

        This is the guard for the worst bug in this file. Previously, if the
        first action in a fresh process was a write, add_vectors() found
        self.index None, built a brand-new index of size 1, and _persist_index()
        then overwrote the real index on disk with it. The history was gone, and
        the truncated file passed every consistency check on reload.

        Serialised: the startup warm-up and the first real query can otherwise
        both see _needs_reindex, both rebuild, and the loser's index overwrites
        the winner's on disk.
        """
        with self._index_lock:
            if self._needs_reindex or self.vector_search.index is None:
                self._reindex_all()

    def warm(self):
        """
        Load the embedding model and index on a background thread.

        sentence-transformers drags in torch; the first encode() of a process
        pays for all of it. That cost used to land inside the first turn's
        save — invisible, after the reply, and easily 40+ seconds. Paying it at
        server startup instead costs the same total once, but nobody is
        waiting on it.
        """
        import threading

        def _load():
            try:
                if self.store.count():
                    self._ensure_index()
                # Warm the cross-encoder ONLY if it is actually in the path.
                # It defaults off (memory_rerank=False) and select-mode never
                # touches it, so loading its 90MB here warmed a model most runs
                # never use — while, on an empty store, the embedder it WAS
                # written for got skipped by the count() guard above.
                if self.retrieval_mode == "vector" and self.use_rerank:
                    _ = self.reranker.model
                # Warm the memory semantic-prefilter embedder (the chosen tier: fast/accurate).
                # That is what the large-corpus prefilter actually loads, and it is the biggest
                # cold cost (torch + weights); paying it here keeps the first retrieval snappy.
                if getattr(self.config, "memory_semantic_prefilter", True):
                    try:
                        from memory import semantic_prefilter
                        semantic_prefilter.warm(self._semantic_model())
                    except Exception as e:
                        logger.warning(f"semantic prefilter warm skipped: {e}")
                logger.info("Memory warmed and ready.")
            except Exception as e:
                # a failed warm just means the old behaviour: lazy-load later
                logger.warning(f"Memory warm-up failed (will lazy-load): {e}")

        threading.Thread(target=_load, name="memory-warm", daemon=True).start()

    def _persist_index(self):
        if self.index_path:
            self.vector_search.save(self.index_path)

    # ------------------------------------------------------------------ write
    def add_turn(self, summary: str, tags: List[str], raw_content: str,
                 reindex: bool = True, project_id: Optional[str] = None,
                 conversation_id: Optional[str] = None):
        if reindex:
            self._ensure_index()        # never append to a phantom index
        # embed exactly what gets indexed and reranked (memory/doc.py)
        doc = build_embed_doc({"summary": summary, "tags": tags,
                               "raw_content": raw_content})
        emb = self.vector_search.encode([doc])[0].tolist()
        entry_id = self.store.add_entry(summary, tags, raw_content, embeddings=emb,
                                        project_id=project_id,
                                        conversation_id=conversation_id,
                                        embedding_model=self.config.vector_model)
        if reindex:
            with self._index_lock:            # never mutate the index a search may be reading
                self.vector_search.add_vectors([entry_id], [emb])
            self._needs_reindex = False
            self._persist_index()
        else:
            self._needs_reindex = True
        return entry_id

    async def add_turn_async(self, summary: str, tags: List[str], raw_content: str,
                             reindex: bool = True,
                             project_id: Optional[str] = None,
                             conversation_id: Optional[str] = None):
        """Same as add_turn but keeps the encode off the event loop."""
        return await asyncio.get_running_loop().run_in_executor(
            None, self.add_turn, summary, tags, raw_content, reindex,
            project_id, conversation_id)

    def add_turns(self, turns: List[dict]):
        self._ensure_index()
        ids, embs = [], []
        for turn in turns:
            summary = turn.get("summary", "")
            tags = turn.get("tags", [])
            raw_content = turn.get("raw_content", "")
            # same doc definition as add_turn; a batch insert that embedded
            # different text would seed the index with vectors that live in a
            # slightly different space from every other row
            doc = build_embed_doc({"summary": summary, "tags": tags,
                                   "raw_content": raw_content})
            emb = self.vector_search.encode([doc])[0].tolist()
            entry_id = self.store.add_entry(
                summary, tags, raw_content, embeddings=emb,
                project_id=turn.get("project_id"),
                conversation_id=turn.get("conversation_id"),
                embedding_model=self.config.vector_model)
            ids.append(entry_id)
            embs.append(emb)
        with self._index_lock:
            self.vector_search.add_vectors(ids, embs)
        self._persist_index()
        return ids

    async def add_turns_async(self, turns: List[dict]):
        """Batch insert without blocking the event loop (mirrors add_turn_async)."""
        return await asyncio.get_running_loop().run_in_executor(
            None, self.add_turns, turns)

    # ------------------------------------------------------------------ delete
    def forget(self, entry_id: int) -> bool:
        """
        Remove a memory from BOTH stores.

        SQLite and FTS5 handled deletion already; FAISS did not, so a forgotten
        entry left its vector behind and search returned a ghost id that
        get_entry() could not resolve - a silent gap in the context, with no
        error anywhere.
        """
        removed = self.store.delete_entry(entry_id)
        if not removed:
            return False
        self._ensure_index()
        with self._index_lock:              # remove_ids compacts storage; no concurrent search
            dropped = self.vector_search.remove([entry_id])
        if dropped < 0:
            self._needs_reindex = True      # index cannot remove; force a rebuild
        elif self.index_path:
            self._persist_index()
        return True

    async def forget_async(self, entry_id: int) -> bool:
        return await asyncio.get_running_loop().run_in_executor(
            None, self.forget, entry_id)

    # ------------------------------------------------------------------- read
    async def _recall(self, query: str, top_k: int,
                      project_id: Optional[str] = None,
                      exclude_conversation_id: Optional[str] = None,
                      exclude_conversation_after: Optional[float] = None
                      ) -> List[Tuple[int, float]]:
        """Stage 1: dense + sparse, fused with reciprocal rank fusion."""
        loop = asyncio.get_running_loop()
        # over-fetch on the dense side: it cannot filter by project in FAISS,
        # so scoping happens after the search and would otherwise starve the
        # candidate pool.
        dense_k = top_k * 8 if project_id else top_k * 4

        def _locked_search():
            with self._index_lock:          # never read the index while warm/forget mutates it
                return self.vector_search.search(query, top_k=dense_k)
        vec = await loop.run_in_executor(None, _locked_search)
        fts = await loop.run_in_executor(
            None, lambda: self.store.search_fts(
                query, top_k=top_k * 4, project_id=project_id,
                exclude_conversation_id=exclude_conversation_id,
                exclude_conversation_after=exclude_conversation_after))

        if project_id or exclude_conversation_id:
            scope = self.store.scope_of([cid for cid, _ in vec])
            def in_scope(cid: int) -> bool:
                s = scope.get(cid)
                if s is None:
                    return True                       # unknown row: don't hide it
                if project_id and s["project_id"] and s["project_id"] != project_id:
                    return False
                if (exclude_conversation_id
                        and s["conversation_id"] == exclude_conversation_id):
                    if exclude_conversation_after and s["created_at"] < exclude_conversation_after:
                        return True
                    return False
                return True
            vec = [(cid, sc) for cid, sc in vec if in_scope(cid)][:top_k * 4]

        rrf, k_rrf = {}, 60
        for rank, (cid, _) in enumerate(vec):
            rrf[cid] = rrf.get(cid, 0.0) + 1.0 / (k_rrf + rank + 1)
        for rank, (cid, _) in enumerate(fts):
            rrf[cid] = rrf.get(cid, 0.0) + 1.0 / (k_rrf + rank + 1)
        return sorted(rrf.items(), key=lambda x: x[1], reverse=True)

    def _apply_recency(self, ranked: List[Tuple[int, float]]
                       ) -> List[Tuple[int, float]]:
        """
        Re-order by relevance, breaking ties toward newer memories.

        The old form was `score * (1 + weight*freshness)`, which assumes a
        POSITIVE score. ms-marco logits are frequently negative (the reranker
        says so itself), and multiplying a negative by >1 makes it MORE
        negative — so the newest, most relevant memory was pushed DOWN in
        exactly the regime the codebase documents as normal.

        Now the sort KEY is min-max normalised to [0,1] first (sign-independent)
        and then nudged by freshness, while the returned pairs keep their
        ORIGINAL scores so the floor/confidence thresholds in decide() still
        mean what they meant. Normalisation also guarantees the promise in the
        old docstring: the least-relevant item maps to 0 and no freshness bonus
        can lift it over a genuinely more relevant one.
        """
        if not self.recency_weight or len(ranked) < 2:
            return ranked
        scope = self.store.scope_of([cid for cid, _ in ranked])
        stamps = [s["created_at"] for s in scope.values() if s.get("created_at")]
        if len(stamps) < 2:
            return ranked
        newest, oldest = max(stamps), min(stamps)
        span_t = max(newest - oldest, 1.0)
        scores = [s for _, s in ranked]
        lo, hi = min(scores), max(scores)
        span_s = (hi - lo) or 1.0

        def key(item):
            cid, score = item
            norm = (score - lo) / span_s                # 0 worst .. 1 best, sign-safe
            created = (scope.get(cid) or {}).get("created_at")
            fresh = 0.5 if created is None else (created - oldest) / span_t
            return norm * (1.0 + self.recency_weight * fresh)

        return sorted(ranked, key=key, reverse=True)

    async def _llm_select(self, query: str, candidate_ids: List[int],
                          top_k: int, budget=None) -> Optional[List[int]]:
        """Stage 3 fallback. Returns None when it cannot produce an answer."""
        blocks = []
        for cid in candidate_ids:
            entry = self.store.get_entry(cid)
            if entry:
                blocks.append(f"ID {cid}: {entry.get('summary', '')}")
        if not blocks:
            return None
        prompt = (
            f"You are a strict memory router. A user asked: '{query}'.\n"
            f"Below are summaries of past decisions with their integer IDs:\n"
            + "\n".join(blocks) +
            "\n\nReturn ONLY a JSON array of the integer IDs that are highly "
            "relevant to solving the user's query. If none are relevant, return []. "
            "Do not explain.")
        try:
            # same resolution as every other helper call: the configured fast
            # model, falling back to the main model — never a retired hardcode
            model = self._selector_model() or "gemini/gemini-3.6-flash"
            from thinking.llm import acompletion
            resp = await acompletion(
                model, messages=[{"role": "user", "content": prompt}],
                config=self.config, temperature=0.0)
            if budget is not None:
                # stage 3 is a full round trip and fires on every ambiguous
                # query; it belongs in the run total like any other call
                try:
                    budget.record(model, resp, phase="memory")
                except Exception:
                    pass
            content = resp.choices[0].message.content.strip()
            for fence in ("```json", "```"):
                if content.startswith(fence):
                    content = content[len(fence):]
            content = content.rstrip("`").strip()
            ids = json.loads(content)
            if not isinstance(ids, list):
                return None
            return [i for i in ids if i in candidate_ids][:top_k]
        except Exception as e:
            logger.warning(f"Stage 3 LLM selector failed: {e}")
            return None

    async def search(self, query: str, top_k: int = 5,
                     project_id: Optional[str] = None,
                     exclude_conversation_id: Optional[str] = None,
                     budget=None,
                     exclude_conversation_after: Optional[float] = None) -> List[int]:
        """
        Ranked memory ids for a query. `get_context` renders these; the
        `search_memory` tool exposes them to the agent directly.

        Splitting this out matters for a reason that is not obvious: the only
        memory tool the agent had was `fetch_memory(entry_id)`, which needs an
        id it can only learn from an already-injected context block. When
        retrieval returned nothing, the model had no way to look at memory at
        all - so it reached for `ls` and `grep` on the database folder. That
        was not the model being stupid; it was the only door left open.
        """
        if self.retrieval_mode != "vector":
            return await self._select(query, top_k, project_id,
                                      exclude_conversation_id, budget,
                                      exclude_conversation_after=exclude_conversation_after)
        try:
            loop = asyncio.get_running_loop()
            # Empty corpus first: it is one cheap SQLite COUNT, and skipping
            # it meant a brand-new project paid a full encoder cold-load and
            # index build just to discover there was nothing to search. That
            # was most of a 25-second "Recalling" stall with 0 calls in it.
            if not self.store.count():
                return []
            if self._needs_reindex or self.vector_search.index is None:
                await loop.run_in_executor(None, self._ensure_index)

            candidates = await self._recall(query, top_k, project_id,
                                            exclude_conversation_id,
                                            exclude_conversation_after)
            if not candidates:
                logger.info("Stage 1 hybrid recall found nothing.")
                return []

            pool = candidates[:max(top_k * 4, 20)]
            pool_entries = self.store.get_entries([cid for cid, _ in pool])
            pool = [(cid, sc) for cid, sc in pool if cid in pool_entries]
            if not pool:
                self._needs_reindex = True
                return []
            reranked, selected, confident = await loop.run_in_executor(
                None, lambda: self._rank(pool, pool_entries, query, top_k))
            # `or not selected` used to short-circuit here, which meant an
            # empty stage-2 result returned nothing WITHOUT consulting the
            # selector — the same hole as the confident-empty verdict in
            # Reranker.decide. An empty selection is the strongest reason to
            # escalate, not a reason to give up.
            if confident:
                return selected

            # Escalation pool ordered by the STAGE-1 FUSED ranking, not by the
            # cross-encoder that just failed to decide: a target the reranker
            # scored low but fusion ranked high must still reach the selector
            # (item 8). `pool` is already in fused order.
            pool_ids = [cid for cid, _ in pool[:max(top_k * 2, top_k)]]
            chosen = await self._llm_select(query, pool_ids, top_k, budget=budget)
            if chosen is None:
                # selector unavailable/errored — keep the best available ranking
                # (ignore the floor) rather than returning nothing (item 9)
                return selected or [cid for cid, _ in reranked[:top_k]]
            return chosen
        except Exception as e:
            logger.error(f"Memory search failed: {e}", exc_info=True)
            return []

    async def get_context(self, query: str, top_k: int = 5,
                          project_id: Optional[str] = None,
                          exclude_conversation_id: Optional[str] = None,
                          budget=None,
                          exclude_conversation_after: Optional[float] = None) -> str:
        if self.retrieval_mode != "vector":
            try:
                ids = await self._select(query, top_k, project_id,
                                         exclude_conversation_id, budget,
                                         exclude_conversation_after=exclude_conversation_after)
                return self._build_context_string(ids) if ids else ""
            except Exception as e:
                logger.error(f"Memory selection failed: {e}", exc_info=True)
                return ""
        try:
            loop = asyncio.get_running_loop()
            # count first — see search(): never build infrastructure to
            # query a corpus that has no rows
            if not self.store.count():
                return ""
            if self._needs_reindex or self.vector_search.index is None:
                await loop.run_in_executor(None, self._ensure_index)

            async def _fallback_newest():
                fallback = await loop.run_in_executor(
                    None, lambda: self.store.list_summaries(
                        project_id=project_id,
                        exclude_conversation_id=exclude_conversation_id,
                        limit=top_k,
                        exclude_conversation_after=exclude_conversation_after))
                return self._build_context_string([c["id"] for c in fallback])

            # ---- Stage 1: recall ----
            candidates = await self._recall(query, top_k, project_id,
                                            exclude_conversation_id,
                                            exclude_conversation_after)
            if not candidates:
                logger.info("Stage 1 hybrid recall found nothing. Falling back to newest.")
                return await _fallback_newest()

            # ---- Stage 2: cross-encoder scores AND decides ----
            pool = candidates[:max(top_k * 4, 20)]
            # fetch only the rows we are about to score. get_all_summaries_and_tags()
            # pulled the entire corpus - raw_content included - on every query.
            pool_entries = self.store.get_entries([cid for cid, _ in pool])
            # a candidate whose row has since been deleted is a stale index entry
            pool = [(cid, sc) for cid, sc in pool if cid in pool_entries]
            if not pool:
                logger.info("All stage-1 candidates were stale; index needs a rebuild.")
                self._needs_reindex = True
                return await _fallback_newest()

            reranked, selected, confident = await loop.run_in_executor(
                None, lambda: self._rank(pool, pool_entries, query, top_k))

            if confident:
                if not selected:
                    logger.info("Stage 2 rejected every candidate. Falling back to newest.")
                    return await _fallback_newest()
                logger.info(f"Stage 2 decided without the LLM: "
                            f"{len(selected)} block(s).")
                return self._build_context_string(selected)

            # ---- Stage 3 ----
            logger.info("Escalating to the LLM selector.")
            # Pool ordered by the STAGE-1 FUSED ranking (item 8), not by the
            # cross-encoder that just abstained.
            pool_ids = [cid for cid, _ in pool[:max(top_k * 2, top_k)]]
            chosen = await self._llm_select(query, pool_ids, top_k, budget=budget)
            if chosen is None:
                # selector unavailable — fall back to the best ranking, ignoring
                # the floor, rather than to an empty `selected` (item 9)
                logger.info("LLM selector unavailable; using the ranking.")
                chosen = selected or [cid for cid, _ in reranked[:top_k]]
            elif not chosen:
                logger.info("LLM selector judged nothing relevant.")
                return ""
            return self._build_context_string(chosen)

        except Exception as e:
            logger.error(f"Pipeline error during get_context: {e}", exc_info=True)
            return ""

    def _build_context_string(self, ids: List[int]) -> str:
        import re
        if not ids:
            return ""
        # One batched fetch instead of a fresh get_entry() connection per id
        # (N+1). get_entries returns {id: entry}; iterate in the caller's order.
        try:
            entries = self.store.get_entries(list(ids))
        except Exception:
            entries = {eid: self.store.get_entry(eid) for eid in ids}
        result = []
        for entry_id in ids:
            entry = entries.get(entry_id)
            if entry:
                summary = entry.get("summary", "")
                tags_str = " ".join(entry.get("tags", []))
                raw_content = entry.get("raw_content", "")
                block = f"--- Context Block {entry_id} ---\nSummary: {summary}\nTags: {tags_str}"
                
                if raw_content:
                    # Structure the flat transcript into markdown blocks
                    pattern = r"(?m)^(Thought:|Action:|Result:)\s*(.*?)(?=\n^(?:Thought|Action|Result):|\Z)"
                    def repl(m):
                        kind = m.group(1).replace(":", "")
                        content = m.group(2).strip()
                        if kind == "Thought":
                            return f"**My Thought Block (`thinking`)**:\n```\n{content}\n```\n"
                        elif kind == "Action":
                            return f"**Tool Call**:\n```\n{content}\n```\n"
                        elif kind == "Result":
                            return f"**Tool Result**:\n```\n{content}\n```\n"
                        return m.group(0)
                        
                    structured_content = re.sub(pattern, repl, raw_content, flags=re.DOTALL)
                    block += f"\n\n{structured_content}"
                result.append(block)
        return "\n\n".join(result)
