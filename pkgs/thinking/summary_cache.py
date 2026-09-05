"""
summary_cache.py — the precomputed, query-only semantic router (funnel Stage 2, flat).

Built ONCE at launch, then incrementally: for every function in the repo — enumerated
via `canonical_diff.function_units`, the existing multi-language tree-sitter index (NOT
a new graph) — compute a deterministic TF-IDF keyword summary (`code_summary`) and
embed the SUMMARY, not the raw body, through the code embedder. Each row stores
{file, name, line, end_line, hash, vector}, keyed by repo root; only functions whose
source changed get re-embedded (content-hash incremental).

At query time `route()` embeds the ONE prompt and cosine-ranks the cached vectors —
zero per-run corpus embedding, so the 90 s Ollama timeout is gone by construction.
Guarded: no embedder or a cold/missing cache -> `route()` returns None and the caller
falls back to the bounded per-run embed. Embedding short summaries with a small code
model (jina-v2-small-code / ONNX-INT8) makes the launch build cheap.
"""
from __future__ import annotations

import hashlib
import os
import threading
from typing import Dict, List, Optional

try:
    from memory.logger import get_logger
    logger = get_logger(__name__)
except Exception:                       # a diagnostic must never fail to import
    import logging
    logger = logging.getLogger(__name__)

_MEM: dict = {}                         # cache_path -> data dict (in-process)
_LOCK = threading.Lock()
_BUILDING: set = set()


def available() -> bool:
    try:
        from thinking import semantic_index as si
        return bool(si.available())
    except Exception:
        return False


def _key(root: str) -> str:
    return hashlib.sha256(os.path.abspath(root).encode()).hexdigest()[:12]


def _cache_path(root: str) -> Optional[str]:
    try:
        import bootstrap
        return str(bootstrap.get_app_dir() / f"summary_{_key(root)}.npz")
    except Exception:
        return None


def _embedder_id() -> str:
    """Identity of the active code embedder, mixed into every row's fingerprint so a
    model switch (e.g. ollama/jina -> onnx/jina-int8) invalidates the whole cache. The
    vectors live in a DIFFERENT space per backend; silently reusing them would leave
    the corpus on the old model while only queries used the new one. Mirrors the model
    salt semantic_index already puts in its own warm-start signature."""
    try:
        from thinking import semantic_index as si
        return str(si._model_name() or "")
    except Exception:
        return ""


def _fingerprint(raw: str, summary: str, embed_id: str = "") -> str:
    return hashlib.md5(
        (embed_id + "\x00" + raw + "\x00" + summary).encode("utf-8", "replace")
    ).hexdigest()


def _load_disk(path: Optional[str]):
    import numpy as np
    if not path or not os.path.exists(path):
        return None
    try:
        with np.load(path, allow_pickle=True) as z:
            return {"files": [str(x) for x in z["files"]],
                    "names": [str(x) for x in z["names"]],
                    "lines": [int(x) for x in z["lines"]],
                    "ends": [int(x) for x in z["ends"]],
                    "hashes": [str(x) for x in z["hashes"]],
                    "v": np.asarray(z["v"], dtype=np.float32)}
    except Exception:
        return None


def _embed(texts: List[str]):
    """Embed summary strings via the code embedder, L2-normalised (defensive: the
    Ollama/llama.cpp backends swallow normalize_embeddings)."""
    import numpy as np
    from thinking import semantic_index as si
    mat = np.asarray(si._get_model().encode(texts), dtype=np.float32)
    if mat.ndim == 1:
        mat = mat.reshape(1, -1)
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return mat / norms


def build(root: str, max_files: int = 20000) -> Optional[int]:
    """Enumerate functions, summarize, embed the summaries incrementally, persist.
    Returns the function count, or None if the embedder is unavailable."""
    if not available():
        return None
    import numpy as np
    from thinking import canonical_diff as cd, code_summary as csum
    logger.info(f"summary cache: building for {root} (indexing functions)…")
    units = cd.function_units(root, max_files=max_files)
    if not units:
        return 0
    summaries = csum.summarize_corpus(units)                     # deterministic, fast
    emb_id = _embedder_id()                                      # salts every fingerprint
    path = _cache_path(root)
    old = _load_disk(path)
    old_map: Dict[tuple, tuple] = {}
    if old:
        for i, f in enumerate(old["files"]):
            old_map[(f, old["names"][i], old["lines"][i])] = (old["hashes"][i], old["v"][i])

    rows: List[list] = []       # [file, name, line, end, hash, vec|None, summary]
    to_embed: List[str] = []
    to_idx: List[int] = []
    for i, u in enumerate(units):
        summ = csum.summary_text(summaries[i]) or u["name"]
        h = _fingerprint(u["raw"], summ, emb_id)
        prev = old_map.get((u["file"], u["name"], u["line"]))
        vec = prev[1] if (prev and str(prev[0]) == h) else None
        rows.append([u["file"], u["name"], u["line"], u["end_line"], h, vec, summ])
        if vec is None:
            to_embed.append(summ)
            to_idx.append(i)
    if to_embed:
        # Embed in CHUNKS with progress logging: a cold build over hundreds of
        # functions on a slow embedder used to run silently for minutes with no way to
        # tell building-slowly from stuck. Each chunk logs, so aeve.log shows progress.
        logger.info(f"summary cache: embedding {len(to_embed)} summary(ies) "
                    f"(one-time; incrementally cached after)…")
        chunk = 128
        parts = []
        for c in range(0, len(to_embed), chunk):
            parts.append(_embed(to_embed[c:c + chunk]))
            logger.info(f"summary cache: embedded "
                        f"{min(c + chunk, len(to_embed))}/{len(to_embed)}…")
        new = np.concatenate(parts, axis=0)
        for pos, i in enumerate(to_idx):
            rows[i][5] = new[pos]

    V = np.asarray([r[5] for r in rows], dtype=np.float32)
    data = {"files": [r[0] for r in rows], "names": [r[1] for r in rows],
            "lines": [r[2] for r in rows], "ends": [r[3] for r in rows],
            "hashes": [r[4] for r in rows], "v": V}
    if path:
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            np.savez_compressed(path, files=np.array(data["files"]),
                                names=np.array(data["names"]),
                                lines=np.array(data["lines"]),
                                ends=np.array(data["ends"]),
                                hashes=np.array(data["hashes"]), v=V)
        except Exception as e:
            logger.debug(f"summary cache: save failed ({e}).")
    with _LOCK:
        _MEM[path or os.path.abspath(root)] = data
    logger.info(f"summary cache: {len(units)} function(s) "
                f"({len(to_embed)} (re)embedded) for {root}.")
    return len(units)


def prebuild_async(root: str) -> None:
    """Build the cache in the background so the NEXT localize is instant (this one
    falls back to the bounded embed). Fires at most once per root at a time."""
    if not available():
        return
    keyp = _cache_path(root) or os.path.abspath(root)
    with _LOCK:
        if keyp in _BUILDING:
            return
        _BUILDING.add(keyp)

    def _run():
        try:
            build(root)
        except Exception as e:
            logger.warning(f"summary cache prebuild failed for {root}: {e}")
        finally:
            with _LOCK:
                _BUILDING.discard(keyp)

    threading.Thread(target=_run, daemon=True, name="summary-cache-prebuild").start()
    logger.info(f"summary cache: building in the background for {root} "
                f"(this run uses the per-run embed; the next is instant).")


def route(root: str, query: str, only_files: Optional[List[str]] = None,
          top_k: int = 200, floor: float = 0.15) -> Optional[List[Dict]]:
    """Query-only semantic route over the cached summaries. Returns ranked
    [{file,name,line,end_line,score}] best-first, or None when the cache/embedder is
    unavailable (the caller then falls back to the per-run embed)."""
    if not query or not available():
        return None
    import numpy as np
    path = _cache_path(root)
    memk = path or os.path.abspath(root)
    with _LOCK:
        data = _MEM.get(memk)
    if data is None:
        data = _load_disk(path)
        if data is not None:
            with _LOCK:
                _MEM[memk] = data
    if not data or np.asarray(data["v"]).size == 0:
        return None
    try:
        qv = np.asarray(_embed([query])[0], dtype=np.float32)
        sims = np.asarray(data["v"], dtype=np.float32) @ qv
    except Exception as ex:
        logger.debug(f"summary cache: query embed failed ({ex}).")
        return None
    allow = set(only_files) if only_files else None
    out: List[Dict] = []
    for i in np.argsort(-sims):
        if float(sims[i]) < floor:
            break
        rel = str(data["files"][i])
        if allow is not None and rel not in allow:
            continue
        out.append({"file": rel, "name": str(data["names"][i]),
                    "line": int(data["lines"][i]), "end_line": int(data["ends"][i]),
                    "score": float(sims[i])})
        if len(out) >= top_k:
            break
    return out or None
