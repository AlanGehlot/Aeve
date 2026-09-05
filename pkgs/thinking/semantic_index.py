"""
Optional semantic layer for find_symbol.

Embeds each symbol (qualified name + signature) with a code embedder and ranks a query by
MEANING — so a concept like "make it harder to play" reaches the right function (`AIPlayer`)
with no shared words. This is the thing lexical + thesaurus provably cannot do (measured:
2% vs ~86% top-5 on hard cases).

Fully optional and guarded: if sentence-transformers or the model is missing, every entry
point returns None and find_symbol falls back to lexical + thesaurus. Offline after a
one-time model download; point `code_embedder` (config) or the default at a LOCAL folder for
air-gapped installs. Query cost is ~tens of ms (embed one string + dot product over cached
vectors); the corpus is embedded ONCE and cached to disk, then only changed sets rebuild.

Enable with the env var AEVE_SEMANTIC=1 (or a config.semantic_search flag, if you add one).
For big repos, pre-build the cache so the first lookup never blocks:
    python -m thinking.semantic_index <project_root>
"""
from __future__ import annotations
import os, hashlib, threading
import tempfile

try:
    from memory.logger import get_logger
    logger = get_logger(__name__)
except Exception:                       # a diagnostic must never fail to import
    import logging
    logger = logging.getLogger(__name__)

_MODEL = None
_MODEL_NAME = ""
_LOCK = threading.Lock()
_MEM: dict = {}                         # cache_path -> (sig, qnames, vecs)
MAX_SYNC_BUILD = 500                   # don't block a lookup embedding a huge repo inline


def _model_name() -> str:
    """The code-search model — never inherit the memory semantic model."""
    try:
        from config import DEFAULT_CONFIG
        return (getattr(DEFAULT_CONFIG, "code_embedder", "") or
                "ollama/jina/jina-embeddings-v2-base-en")
    except Exception:
        return "ollama/jina/jina-embeddings-v2-base-en"


def available() -> bool:
    try:
        model = _model_name()
        if str(model).startswith("ollama/"):
            import httpx, numpy  # noqa: F401
        elif str(model).startswith("onnx/"):
            from memory.onnx_embedder import available as _onnx_ok
            return _onnx_ok(model)
        elif str(model).startswith("llamacpp/"):
            import llama_cpp, numpy  # noqa: F401
        else:
            import sentence_transformers, numpy  # noqa: F401
        return True
    except Exception:
        return False


def _ensure_transformers_compat() -> None:
    """Let jina load under a modern transformers without pinning it.

    jina's trust_remote_code modeling file does
    `from transformers.pytorch_utils import find_pruneable_heads_and_indices`.
    Newer transformers moved/removed that symbol, and the resulting ImportError
    is what silently killed semantic code search — which is exactly why the
    model then falls back to reading whole files instead of pulling the one
    relevant symbol. The function is imported at module load but NOT called
    during encoding, so re-providing the name is enough to let jina import; the
    body below is transformers' own implementation, in case anything ever does
    call it. Best-effort: any failure just leaves semantic search off, as before.
    """
    try:
        import transformers.pytorch_utils as _pu
        if hasattr(_pu, "find_pruneable_heads_and_indices"):
            return
        import torch

        def find_pruneable_heads_and_indices(heads, n_heads, head_size,
                                             already_pruned_heads):
            mask = torch.ones(n_heads, head_size)
            heads = set(heads) - already_pruned_heads
            for head in heads:
                head = head - sum(1 if h < head else 0 for h in already_pruned_heads)
                mask[head] = 0
            mask = mask.view(-1).contiguous().eq(1)
            index = torch.arange(len(mask))[mask].long()
            return heads, index

        _pu.find_pruneable_heads_and_indices = find_pruneable_heads_and_indices
        logger.info("semantic index: shimmed find_pruneable_heads_and_indices "
                    "for transformers compat — jina can load without a pin.")
    except Exception as e:
        logger.debug(f"transformers compat shim skipped: {e}")


def _get_model():
    global _MODEL, _MODEL_NAME
    requested = _model_name()
    if _MODEL is not None and _MODEL_NAME == requested:
        return _MODEL
    with _LOCK:
        m_name = _model_name()
        if _MODEL is None or _MODEL_NAME != m_name:
            if str(m_name).startswith("ollama/"):
                from memory.ollama_embedder import OllamaEmbedder
                _MODEL = OllamaEmbedder(m_name)
                logger.info(f"semantic index: loaded Ollama API for {m_name}")
            elif str(m_name).startswith("onnx/"):
                from memory.onnx_embedder import OnnxEmbedder
                _MODEL = OnnxEmbedder(m_name)
                logger.info(f"semantic index: loaded ONNX Runtime embedder for {m_name}")
            elif str(m_name).startswith("llamacpp/"):
                from memory.llamacpp_embedder import LlamaCppEmbedder
                _MODEL = LlamaCppEmbedder(m_name)
                logger.info(f"semantic index: loaded llama.cpp natively for {m_name}")
            else:
                _ensure_transformers_compat()
                from sentence_transformers import SentenceTransformer
                allow_remote_code = os.environ.get("AEVE_ALLOW_REMOTE_MODEL_CODE") == "1"
                _MODEL = SentenceTransformer(m_name, trust_remote_code=allow_remote_code)
                logger.info(f"semantic index: loaded {m_name}")
            _MODEL_NAME = m_name
    return _MODEL


def _sig(symbols) -> str:
    """Identity of the exact corpus that was embedded.

    A qualified name alone is not enough: a function can keep its name while
    its signature, docstring, or extracted identifier context changes.  Reusing
    its old vector after that edit makes semantic results look warm but rank the
    previous version of the code.  Include the text actually handed to the
    embedder, plus the configured model, so either change invalidates the cache.
    """
    h = hashlib.md5()
    h.update(_model_name().encode("utf-8")); h.update(b"\0")
    # ORDER-INDEPENDENT: the signature must identify the CORPUS (the set of
    # (qname, text) pairs), NOT the order the DB happened to return them in. The
    # `SELECT ... FROM nodes` that builds `symbols` has no ORDER BY, so SQLite can
    # return a different row order each launch; hashing in order then changed the
    # signature every time and forced a full re-embed of an unchanged corpus (the
    # "building from 0 on every launch" bug). Hash a SORTED set of per-symbol
    # digests so the same corpus always yields the same signature.
    digests = sorted(
        hashlib.md5((q + "\x00" + text).encode("utf-8", "replace")).digest()
        for q, text in symbols)
    for d in digests:
        h.update(d)
    return h.hexdigest()[:12]


#: Cache paths currently being embedded on a background thread, so an over-cap
#: lookup kicks off exactly ONE build and later lookups don't pile up duplicates.
_BG_BUILDING = set()
_BG_LOCK = threading.Lock()


def _build_and_cache(symbols, qnames, sig, cache_path):
    """Embed symbols incrementally, reusing cached vectors for unchanged files."""
    import numpy as np
    import hashlib
    try:
        from server_state import _server_emit
    except ImportError:
        _server_emit = lambda e, p: None

    try:
        # 1. Load old cache if available
        old_cache = {}
        if os.path.exists(cache_path):
            try:
                with np.load(cache_path, allow_pickle=True) as z:
                    if "qnames" in z and "hashes" in z and "v" in z:
                        for q, h, v in zip(z["qnames"], z["hashes"], z["v"]):
                            old_cache[q] = (h, v)
            except Exception:
                pass

        def get_hash(text):
            return hashlib.md5(text.encode("utf-8")).hexdigest()

        # 2. Identify which symbols need encoding
        final_vecs = [None] * len(symbols)
        final_hashes = []
        to_encode_texts = []
        to_encode_indices = []

        for i, (q, t) in enumerate(symbols):
            h = get_hash(t)
            final_hashes.append(h)
            if q in old_cache and old_cache[q][0] == h:
                final_vecs[i] = old_cache[q][1]
            else:
                to_encode_texts.append(t)
                to_encode_indices.append(i)

        # 3. Encode only the new/changed files
        if to_encode_texts:
            model = _get_model()
            total = len(to_encode_texts)
            chunk_size = 500
            new_vecs_list = []
            
            for i in range(0, total, chunk_size):
                try:
                    import threading, time
                    if threading.current_thread().name == "project-prewarm":
                        from server_state import current_task
                        while current_task.running:
                            time.sleep(1)
                except Exception:
                    pass
                    
                chunk = to_encode_texts[i:i+chunk_size]
                v = model.encode(chunk, normalize_embeddings=True, show_progress_bar=False)
                new_vecs_list.append(v)
                pct = min(100, int((i + len(chunk)) / total * 100))
                _server_emit("PROJECT_PROGRESS", {
                    "status": f"Updating Semantic Index ({i+len(chunk)} / {total} changed files)",
                    "percent": pct
                })
                
            new_vecs = np.concatenate(new_vecs_list, axis=0) if new_vecs_list else np.array([])
            for idx, vec in zip(to_encode_indices, new_vecs):
                final_vecs[idx] = vec

        vecs = np.array(final_vecs)
        
        # 4. Save the updated cache
        try:
            directory = os.path.dirname(cache_path)
            os.makedirs(directory, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=directory, prefix=".semantic_", suffix=".npz")
            os.close(fd)
            try:
                np.savez_compressed(tmp, v=vecs, sig=sig, qnames=np.array(qnames), hashes=np.array(final_hashes))
                os.replace(tmp, cache_path)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
        except Exception as e:
            logger.error(f"Failed to save semantic cache: {e}")
            pass
        
        _MEM[cache_path] = (sig, qnames, vecs)
        return qnames, vecs
    except Exception as e:
        logger.warning(f"semantic index build failed: {e}")
        return None
    finally:
        _server_emit("PROJECT_PROGRESS", {"status": "Complete", "percent": 100})


def _start_bg_build(symbols, qnames, sig, cache_path):
    """Embed a large corpus in the BACKGROUND so the cache is ready next task —
    instead of a lookup over the inline cap silently giving up forever. Fires at
    most once per cache_path; the current lookup still returns None (the caller
    falls back to lexical) but the next one gets semantic for free."""
    with _BG_LOCK:
        if cache_path in _BG_BUILDING:
            return
        _BG_BUILDING.add(cache_path)

    def _run():
        import time
        # Wait 3 seconds before starting the heavy PyTorch encoding. 
        # This prevents CPU thread-thrashing and gives the main thread's 
        # FTS5 pre-filter time to instantly embed its small chunk and return to the UI!
        time.sleep(3)
        try:
            _build_and_cache(symbols, qnames, sig, cache_path)
            logger.info(f"semantic index: background build done "
                        f"({len(symbols)} symbols) -> {os.path.basename(cache_path)}")
        finally:
            with _BG_LOCK:
                _BG_BUILDING.discard(cache_path)

    threading.Thread(target=_run, daemon=True, name="project-prewarm").start()
    logger.info(f"semantic index: {len(symbols)} symbols over the inline cap "
                f"({MAX_SYNC_BUILD}); building in the BACKGROUND — semantic search "
                f"will be ready on the next task (lexical is used until then).")


def _index(symbols, cache_path):
    """(qnames, vecs) from memory/disk cache, built once if needed. None on failure/skip."""
    if not symbols:
        return None
    import numpy as np
    sig = _sig(symbols)
    mem = _MEM.get(cache_path)
    if mem and mem[0] == sig:
        return mem[1], mem[2]
    qnames = [q for q, _ in symbols]
    if os.path.exists(cache_path):                     # warm start: load cached vectors
        try:
            with np.load(cache_path, allow_pickle=True) as z:
                if str(z["sig"]) == sig:
                    vecs = z["v"]
                    # C1 — align names to the SAVED vector order. `_sig` is
                    # deliberately order-INDEPENDENT (the corpus can come back from
                    # SQLite in a different row order each launch), so the current
                    # call's `qnames` order need not match `vecs`; pairing them would
                    # report every vector under the wrong symbol. Use the qnames that
                    # were stored alongside these vectors.
                    if "qnames" in z:
                        qnames = [str(q) for q in z["qnames"]]
                    _MEM[cache_path] = (sig, qnames, vecs)
                    return qnames, vecs
        except Exception:
            pass
    if len(symbols) > MAX_SYNC_BUILD:                  # never block a lookup on a huge embed
        _start_bg_build(symbols, qnames, sig, cache_path)   # ...but build it for next time
        return None
    return _build_and_cache(symbols, qnames, sig, cache_path)


def search(query, symbols, cache_path, limit=10):
    """Semantically-ranked qnames for `query`, or None if unavailable."""
    if not available() or not query or not symbols:
        return None
    try:
        import numpy as np
        idx = _index(symbols, cache_path)
        if idx is None:
            return None
        qnames, vecs = idx
        qv = _get_model().encode([query], normalize_embeddings=True)[0]
        scores = vecs @ qv
        
        # Only keep results that actually have some semantic relation to the query
        # A threshold of 0.15 filters out pure noise like "how are you" matching random code
        valid_idxs = np.where(scores > 0.15)[0]
        if len(valid_idxs) == 0:
            return []
            
        # Sort only the valid indices by score descending
        order = valid_idxs[np.argsort(-scores[valid_idxs])][:limit]
        return [qnames[i] for i in order]
    except Exception as e:
        logger.warning(f"semantic search failed: {e}")
        return None


def prebuild(root: str) -> bool:
    """Build the code graph + embed all symbols to the semantic cache for `root`, so the first
    find_symbol semantic lookup in a freshly-added project is instant instead of paying the
    graph build + full embed inline. Safe to run in a background thread; returns True if the
    cache was written, False (quietly) if the embedder is unavailable or the build failed."""
    global MAX_SYNC_BUILD
    
    try:
        from server_state import _server_emit
    except ImportError:
        _server_emit = lambda e, p: None
        
    _server_emit("PROJECT_PROGRESS", {"status": "Starting Project Build...", "percent": 0})
    
    try:
        if not available():
            return False
        import bootstrap
        from aeve_graph.index import build
        root = os.path.abspath(root)
        key = hashlib.sha256(root.encode()).hexdigest()[:12]
        store, _r, _s = build(root, str(bootstrap.get_app_dir() / f"graph_{key}.db"))
        # Own the handle we opened. prebuild() runs on a background thread per
        # project add; without the close each one leaked a sqlite connection for
        # the life of the process.
        try:
            rows = store.db.execute("SELECT qname, doc FROM nodes").fetchall()
        finally:
            try:
                store.close()
            except Exception:
                pass
        syms = [(r[0], f"{r[0]} {r[1] or ''}") for r in rows]
        cache = str(bootstrap.get_app_dir() / f"semantic_{key}.npz")
        # The full symbol embed is the EXPENSIVE half (parse is minutes; embedding
        # every symbol on a laptop is the multi-hour part) and it is purely
        # speculative — find_symbol falls back to lexical without it, and the
        # structural bug locator never uses it. On a huge repo you may want the parse
        # graph (repo-map / lexical find_symbol) WITHOUT paying for the embed:
        # set AEVE_PREWARM_EMBED=0. Default (unset/"1") keeps the current behaviour.
        if os.environ.get("AEVE_PREWARM_EMBED", "1") != "0":
            saved, MAX_SYNC_BUILD = MAX_SYNC_BUILD, 10 ** 9   # force a full build past the inline cap
            try:
                _index(syms, cache)
            finally:
                MAX_SYNC_BUILD = saved
        else:
            logger.info("semantic prebuild: symbol embed skipped "
                        "(AEVE_PREWARM_EMBED=0); parse graph built, lexical only.")
        # NOTE: the funnel's function-summary cache is built ON DEMAND for the exact
        # AUDIT root (localize -> summary_cache.prebuild_async), NOT here — the launch
        # prebuild runs on the PROJECT root, which is usually a parent of the audit
        # sub-tree, so building it here targeted the wrong root and doubled the work.
        ok = os.path.exists(cache)
        logger.info(f"semantic prebuild {'done' if ok else 'skipped'} for {root} "
                    f"({len(syms)} symbols)")
        return ok
    except Exception as e:
        logger.warning(f"semantic prebuild failed for {root}: {e}")
        return False
    finally:
        _server_emit("PROJECT_PROGRESS", {"status": "Complete", "percent": 100})


if __name__ == "__main__":            # pre-build the cache so the first lookup is instant
    import sys
    target = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
    print(f"pre-building semantic index for {target} ...")
    print("done." if prebuild(target) else "build skipped (model unavailable?)")
