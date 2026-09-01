"""
Optional MEANING-based prefilter for large memory corpora.

Where this does and does not matter (this is the whole story — read it before touching it):

  * memory/select.py is the default retriever. Below memory_full_scan_max it hands EVERY
    summary to a cheap LLM, so recall is perfect and nothing here runs. An embedder cannot
    improve on "the model already read all of them"; it can only add cost. So this module is
    deliberately inert for small corpora.

  * Above memory_full_scan_max, select.py narrows with FTS5 bm25 BEFORE the LLM. FTS5 is
    keyword search: a vibe query that shares no words with the memory that answers it
    ("how do i make this cost me less" vs a note about prompt caching) is dropped before the
    model ever sees it. select.py's own docstring says it plainly — that prefilter is the one
    place memory recall can be lost.

This adds a meaning net beside the keyword one: embed the scoped summaries once (cached),
cosine-rank the query, and return an ordering select.py fuses with FTS5 via RRF. The union goes
to the LLM selector, which STILL decides — this widens the candidate net, it does not replace
the judge (that round trip is never removed).

Fully optional and guarded: if sentence-transformers / the model is missing, rank() returns None
and select.py behaves exactly as it did before. The default embedder is the general TEXT model
memory already ships (all-MiniLM), because memory summaries are English prose, not code;
memory_semantic_test.py measures whether the jina code embedder does better on real memories.
Offline after a one-time model download.
"""
from __future__ import annotations

import hashlib
import os
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, List, Optional

from memory.doc import SCHEMA_VERSION, build_embed_doc
from memory.logger import get_logger

logger = get_logger(__name__)

#: Retention for the two caches below. Both hold things big enough that "keep
#: everything forever" is a leak rather than an optimisation: one MiniLM is
#: ~90MB of weights, and one vector block is len(corpus) x dim x 4 bytes (a
#: 20k-memory corpus at 768 dims is ~60MB). A long-lived server that switches
#: project or embedder a few times used to hold every one of them for the life
#: of the process. Evicting only ever costs a reload or a re-embed.
MAX_CACHED_MODELS = 2
MAX_CACHED_VECTOR_SETS = 4
VECTOR_CACHE_TTL_SECONDS = 6 * 3600

_MODELS: "OrderedDict[str, Any]" = OrderedDict()   # model_name -> SentenceTransformer (LRU)
_MEM: "OrderedDict[str, tuple]" = OrderedDict()    # cache_key -> (sig, ids, vecs, stored_at)
_LOCK = threading.Lock()
MAX_SYNC_BUILD = 20000            # never block a query embedding an enormous corpus inline


def available() -> bool:
    try:
        import numpy, sentence_transformers  # noqa: F401
        return True
    except Exception:
        return False


def _trust(model_name: str) -> bool:
    # jina's code model ships a custom module and needs trust_remote_code=True; the plain
    # MiniLM text model must NOT be given that flag. Anything that looks like a code/jina
    # model opts in; everything else loads the ordinary way.
    n = (model_name or "").lower()
    return "jina" in n or "code" in n


#: Some retrievers are ASYMMETRIC — the query and/or the document get a prompt. Skipping it
#: silently throws away several points of recall, so apply the right one per model rather than
#: encoding symmetrically like MiniLM.
#:  * arctic-embed v1 (xs/s/m/l): a query-side prefix only. (v2.0 uses its own prompt_name.)
#:  * EmbeddingGemma: prompts on BOTH sides — a query task line AND a document template.
_ARCTIC_QUERY_PROMPT = "Represent this sentence for searching relevant passages: "
_GEMMA_QUERY_PROMPT = "task: search result | query: "
_GEMMA_DOC_PROMPT = "title: none | text: "


def _is_gemma(model_name: str) -> bool:
    n = (model_name or "").lower()
    return "embeddinggemma" in n or ("gemma" in n and "embed" in n)


def _encode_query(model, model_name: str, query: str):
    n = (model_name or "").lower()
    if _is_gemma(model_name):
        q = _GEMMA_QUERY_PROMPT + query
    elif "arctic-embed" in n and "v2" not in n:
        q = _ARCTIC_QUERY_PROMPT + query
    else:
        q = query
    return model.encode([q], normalize_embeddings=True)[0]


def _doc_text(model_name: str, entry) -> str:
    """Document string to embed. Gemma wants a document-side template; everything else is bare
    (arctic/MiniLM prefix only the query, never the corpus)."""
    base = _text(entry)
    return _GEMMA_DOC_PROMPT + base if _is_gemma(model_name) else base


def _load(model_name: str):
    m = _MODELS.get(model_name)
    if m is not None:
        with _LOCK:
            if model_name in _MODELS:
                _MODELS.move_to_end(model_name)      # keep the LRU order honest
        return m
    with _LOCK:
        m = _MODELS.get(model_name)
        if m is None:
            if str(model_name).startswith("ollama/"):
                from memory.ollama_embedder import OllamaEmbedder
                m = OllamaEmbedder(model_name)
                logger.info(f"memory semantic prefilter: loaded Ollama API for {model_name}")
            elif str(model_name).startswith("onnx/"):
                from memory.onnx_embedder import OnnxEmbedder
                m = OnnxEmbedder(model_name)
                logger.info(f"memory semantic prefilter: loaded ONNX Runtime embedder for {model_name}")
            elif str(model_name).startswith("llamacpp/"):
                from memory.llamacpp_embedder import LlamaCppEmbedder
                m = LlamaCppEmbedder(model_name)
                logger.info(f"memory semantic prefilter: loaded llama.cpp natively for {model_name}")
            else:
                from sentence_transformers import SentenceTransformer
                m = (SentenceTransformer(model_name, trust_remote_code=True)
                     if _trust(model_name) else SentenceTransformer(model_name))
                logger.info(f"memory semantic prefilter: loaded {model_name}")
            _MODELS[model_name] = m
            # Drop the least recently used weights once we hold more than the
            # cap. A retired model is only dropped from the dict — anything
            # mid-encode still holds its own reference, so this cannot pull a
            # model out from under a running query; it just means the next
            # caller who wants it pays the load again.
            while len(_MODELS) > MAX_CACHED_MODELS:
                old, _ = _MODELS.popitem(last=False)
                logger.info(f"memory semantic prefilter: evicted cached model {old} "
                            f"(cap {MAX_CACHED_MODELS}).")
        else:
            _MODELS.move_to_end(model_name)
    return m


def warm(model_name: str) -> bool:
    """Preload the embedder (the expensive torch + weights load, tens of seconds) so the first
    real memory query doesn't pay for it. Returns True on success; a quiet no-op returning False
    if the libs or the model are unavailable — retrieval then just lazy-loads or degrades to
    keyword+LLM. Called from MemoryPipeline.warm() at startup and after a tier change."""
    if not available() or not model_name:
        return False
    try:
        _load(model_name)
        logger.info(f"memory semantic prefilter warmed: {model_name}")
        return True
    except Exception as e:
        logger.warning(f"memory semantic prefilter could not warm {model_name}: {e}")
        return False


def _doc_hash(model_name: str, doc_text: str) -> str:
    """Per-MEMORY cache key: model + schema + the exact document embedded.

    The old cache keyed a whole vector BLOCK by the id-SET, so inserting a single
    memory changed the signature and forced a full re-embed of the entire scoped
    corpus on the very next query -- an O(corpus) latency spike after every write
    in the >full_scan_max regime. Hashing per document instead lets rank() reuse
    every unchanged row and embed only what is new or edited. Model and schema
    are folded in, so a model swap or a doc-definition change (memory/doc.py)
    still invalidates the affected rows -- the same protection the id-set
    signature gave, now at row granularity.
    """
    h = hashlib.md5(f"{model_name or ''}\0{SCHEMA_VERSION}\0".encode())
    h.update((doc_text or "").encode("utf-8", "ignore"))
    return h.hexdigest()[:12]


def _text(entry: Dict[str, Any]) -> str:
    """The document string, straight from the shared definition.

    This used to be summary + tags built locally, while FTS5 indexed the body as
    well — so the ordering returned below and the ordering select.py fused it
    with ranked different documents, and RRF weighted them equally anyway.
    Callers must fetch rows WITH raw_content (see select.py) or this silently
    degrades to the old, narrower text.
    """
    return build_embed_doc(entry)


def _get_cache(key: str):
    """The per-id vector map {id: (doc_hash, vec)} for `key`, or None if absent
    or expired. Incremental: rank() reuses the rows whose doc_hash still matches
    and only embeds the rest, so an insert no longer invalidates the whole set."""
    with _LOCK:
        mem = _MEM.get(key)
        if not mem:
            return None
        if time.time() - mem[1] > VECTOR_CACHE_TTL_SECONDS:
            # The vector map is the largest thing memory keeps resident; a
            # project nobody has queried since this morning should not hold it.
            _MEM.pop(key, None)
            logger.info(f"memory semantic prefilter: vector cache for {key} expired.")
            return None
        _MEM.move_to_end(key)
        return mem[0]


def _put_cache(key: str, vec_map: Dict[int, tuple]) -> None:
    with _LOCK:
        _MEM[key] = (vec_map, time.time())
        _MEM.move_to_end(key)
        while len(_MEM) > MAX_CACHED_VECTOR_SETS:
            old, _ = _MEM.popitem(last=False)
            logger.info(f"memory semantic prefilter: evicted vector cache {old} "
                        f"(cap {MAX_CACHED_VECTOR_SETS}).")


def rank(candidates: List[Dict[str, Any]], query: str, model_name: str,
         cache_path: Optional[str] = None, limit: int = 150) -> Optional[List[int]]:
    """
    Semantically ranked memory ids for `query`, most relevant first — or None when the
    embedder is unavailable or the corpus is over the inline cap.

    `candidates` is the scoped [{id, summary, tags?, raw_content?}, ...] list select.py already
    fetches for the full corpus, so this respects project / conversation scope for free and never
    embeds an out-of-scope memory. raw_content matters: without it the ordering returned here
    ranks a different corpus from the FTS5 ordering it is about to be fused with (memory/doc.py).
    Vectors are cached per memory (keyed by id + a content hash), both in-process and, when a
    cache_path is given, on disk. Inserting or editing a memory re-embeds only that row rather
    than the whole corpus. Bounded by count and TTL.
    """
    if not available() or not query or not candidates or not model_name:
        return None
    try:
        import numpy as np
        ids = [c["id"] for c in candidates]
        docs = [_doc_text(model_name, c) for c in candidates]
        dhashes = [_doc_hash(model_name, d) for d in docs]
        key = cache_path or f"mem::{model_name}"

        # {id: (doc_hash, vec)} -- in-process first, then a warm start from disk.
        vec_map = _get_cache(key)
        if vec_map is None:
            vec_map = {}
            if cache_path and os.path.exists(cache_path):
                try:
                    with np.load(cache_path, allow_pickle=True) as z:
                        d_ids = list(z["ids"])
                        d_h = list(z["dhash"])
                        d_v = z["v"]
                        for j, iid in enumerate(d_ids):
                            vec_map[int(iid)] = (str(d_h[j]), np.asarray(d_v[j]))
                except Exception:
                    vec_map = {}

        # Only embed rows that are new or whose content changed.
        missing = [k for k in range(len(ids))
                   if ids[k] not in vec_map or vec_map[ids[k]][0] != dhashes[k]]
        if missing:
            # The inline cap now bounds the NEW work, not the whole corpus, so a
            # steady-state query embeds a handful of rows and a first-ever build
            # of an enormous corpus still bails to keyword-only.
            if len(missing) > MAX_SYNC_BUILD:
                logger.info(f"memory semantic prefilter: {len(missing)} new/changed summaries "
                            f"over the inline cap ({MAX_SYNC_BUILD}); skipping "
                            f"(keyword prefilter still runs).")
                return None
            new_vecs = _load(model_name).encode(
                [docs[k] for k in missing],
                normalize_embeddings=True, show_progress_bar=False)
            for pos, k in enumerate(missing):
                vec_map[ids[k]] = (dhashes[k], np.asarray(new_vecs[pos]))

        _put_cache(key, vec_map)

        # Persist only when something actually changed. The whole map is rewritten
        # (cheap I/O), but the expensive embedding was paid only for `missing`.
        if cache_path and missing:
            try:
                os.makedirs(os.path.dirname(cache_path) or ".", exist_ok=True)
                all_ids = list(vec_map.keys())
                np.savez_compressed(
                    cache_path,
                    ids=np.array(all_ids),
                    dhash=np.array([vec_map[i][0] for i in all_ids]),
                    v=np.array([vec_map[i][1] for i in all_ids]))
            except Exception:
                pass

        # Assemble this query's matrix in candidate order (every id is present now).
        vecs = np.array([vec_map[i][1] for i in ids])
        qv = _encode_query(_load(model_name), model_name, query)
        order = np.argsort(-(vecs @ qv))[:limit]
        return [ids[i] for i in order]
    except Exception as e:
        logger.warning(f"memory semantic prefilter failed: {e}")
        return None
