from typing import List, Dict, Tuple, Optional
import os
import json
from memory.doc import build_embed_doc
from memory.logger import get_logger

logger = get_logger(__name__)

# faiss / numpy / sentence-transformers are heavy (torch is ~2GB) and only the
# memory pipeline needs them. Importing them at module load made the WHOLE app -
# including the UI server - fail to start when they were missing or half
# installed, which is exactly what "127.0.0.1 refused to connect" looked like.
# They are imported lazily now, so the server always boots and memory simply
# stays unavailable until the libraries are present.

class _Lazy:
    """Imports its module on first attribute access, so `np.array` / `faiss.X`
    work in method bodies without importing anything at module load."""
    def __init__(self, module_name):
        self._name = module_name
        self._mod = None
    def __getattr__(self, attr):
        if self._mod is None:
            import importlib
            self._mod = importlib.import_module(self._name)
        return getattr(self._mod, attr)

np = _Lazy("numpy")
faiss = _Lazy("faiss")

def _np():
    return np

def _faiss():
    return faiss

VECTOR_LIBS_AVAILABLE = None

#: Ceiling on how many vectors the index will hold.
#:
#: IndexFlatIP is an exhaustive scan: every query touches every vector, so cost
#: and memory both grow linearly and forever with a corpus nothing ever removed
#: from. At 384 dims that is ~1.5KB a memory, so this cap is roughly 75MB and a
#: scan the CPU can still do without being noticed.
#:
#: It is deliberately far above sqlite_store.DEFAULT_MAX_ENTRIES: the SQLite
#: retention policy is what actually bounds the corpus, and this is the backstop
#: for a store configured without one. Keeping it slack matters, because
#: MemoryPipeline._reindex_all validates a loaded index by comparing ntotal to
#: the SQLite row count EXACTLY — so an index that has capped itself below the
#: row count reads as corrupt and is rebuilt (once) on every process start.
DEFAULT_MAX_VECTORS = 50000

def vector_libs_available() -> bool:
    global VECTOR_LIBS_AVAILABLE
    if VECTOR_LIBS_AVAILABLE is None:
        # Probe whether the libs are INSTALLED without importing them. Importing
        # sentence_transformers pulls in torch, which is a multi-second load —
        # and this function is called just to show "semantic on/off" when the
        # Memory panel opens, so that import made the panel hang on the whole ML
        # stack even with a handful of memories. importlib.util.find_spec only
        # inspects sys.path, so it is effectively instant. The model itself is
        # still lazy-loaded (VectorSearcher.model) the first time retrieval
        # actually needs it.
        import importlib.util
        try:
            VECTOR_LIBS_AVAILABLE = all(
                importlib.util.find_spec(m) is not None
                for m in ("faiss", "numpy", "sentence_transformers"))
        except Exception as e:
            logger.info(f"Vector memory unavailable ({e}); running without "
                        f"semantic search. Install faiss-cpu and "
                        f"sentence-transformers to enable it.")
            VECTOR_LIBS_AVAILABLE = False
    return VECTOR_LIBS_AVAILABLE

class VectorSearcher:
    def __init__(self, model_name: str = "all-MiniLM-L6-v2",
                 max_vectors: int = DEFAULT_MAX_VECTORS):
        self.model_name = model_name
        self.max_vectors = max_vectors
        self._model = None
        self.index = None
        self.corpus_ids: List[int] = []

    def _newest_ids(self, ids: List[int]) -> List[int]:
        """The `max_vectors` ids to keep, newest first.

        Entry ids come from an AUTOINCREMENT column, so a higher id is a later
        memory. That is a proxy for created_at, used because the dicts reaching
        index_data carry no timestamp — and it is the right proxy: the only way
        it misorders anything is a row inserted with a backdated created_at,
        which costs one arguably-stale vector rather than a wrong answer.
        """
        return sorted(ids, reverse=True)[:self.max_vectors]

    def _enforce_cap(self) -> None:
        """Drop the oldest vectors once the index is over its ceiling."""
        if not self.max_vectors or self.index is None:
            return
        if int(self.index.ntotal) <= self.max_vectors:
            return
        keep = set(self._newest_ids(list(self.corpus_ids)))
        drop = [c for c in self.corpus_ids if c not in keep]
        if not drop:
            return
        logger.info(f"FAISS index over its {self.max_vectors}-vector cap; "
                    f"evicting {len(drop)} oldest vector(s).")
        self.remove(drop)

    @property
    def model(self):
        # Lazy load the model to avoid huge boot times if unused
        if self._model is None:
            if str(self.model_name).startswith("ollama/"):
                from memory.ollama_embedder import OllamaEmbedder
                logger.info(f"Loading Ollama API for model: {self.model_name}...")
                self._model = OllamaEmbedder(self.model_name)
            elif str(self.model_name).startswith("llamacpp/"):
                from memory.llamacpp_embedder import LlamaCppEmbedder
                logger.info(f"Loading llama.cpp natively for model: {self.model_name}...")
                self._model = LlamaCppEmbedder(self.model_name)
            else:
                from sentence_transformers import SentenceTransformer
                logger.info(f"Loading SentenceTransformer model: {self.model_name}...")
                self._model = SentenceTransformer(self.model_name)
        return self._model

    def encode(self, texts: List[str]) -> "object":
        return self.model.encode(texts, convert_to_numpy=True, normalize_embeddings=True)

    def index_data(self, entries: Dict[int, dict]):
        """
        Indexes the provided memory entries into FAISS.
        If the entry already has embeddings in the store, uses them.
        Otherwise, generates them on the fly.
        """
        self.corpus_ids = []
        texts_to_encode = []
        ids_to_encode = []
        embeddings_list = []

        # Trim BEFORE encoding, not after building: a rebuild of an oversized
        # corpus would otherwise pay the embedder for every vector it is about
        # to throw away, which on a cold cache is the most expensive thing this
        # module does.
        if self.max_vectors and len(entries) > self.max_vectors:
            keep = set(self._newest_ids(list(entries.keys())))
            logger.warning(f"{len(entries)} entries exceed the {self.max_vectors}-vector "
                           f"index cap; indexing the newest {len(keep)}. The "
                           f"{len(entries) - len(keep)} oldest stay searchable by "
                           f"keyword (FTS5) but not by vector.")
            entries = {k: v for k, v in entries.items() if k in keep}

        for entry_id, data in entries.items():
            emb = data.get("embeddings")
            emb_model = data.get("embedding_model")
            # Reuse a stored vector ONLY if it was produced by the model we are
            # querying with. Untagged or foreign-model vectors are re-encoded:
            # otherwise a dimension change raised inside np.array (killing every
            # query), and a same-dimension model swap silently mixed two
            # incompatible vector spaces in one index (item 6).
            if emb is not None and len(emb) > 0 and emb_model == self.model_name:
                self.corpus_ids.append(entry_id)
                embeddings_list.append(emb)
            else:
                # Same text FTS5 indexes and the cross-encoder scores. This
                # used to be summary + tags only, which left the dense side of
                # the hybrid search blind to the body of every memory.
                texts_to_encode.append(build_embed_doc(data))
                ids_to_encode.append(entry_id)

        # Generate missing embeddings
        if texts_to_encode:
            logger.info(f"Generating FAISS embeddings for {len(texts_to_encode)} missing entries...")
            new_embeddings = self.encode(texts_to_encode)
            for entry_id, embedding in zip(ids_to_encode, new_embeddings):
                self.corpus_ids.append(entry_id)
                embeddings_list.append(embedding)

        # report which embeddings had to be generated, so the caller can write
        # them back to SQLite instead of re-encoding the whole corpus next time
        self.generated = dict(zip(ids_to_encode,
                                  [e.tolist() if hasattr(e, "tolist") else list(e)
                                   for e in new_embeddings])) if texts_to_encode else {}

        if not embeddings_list:
            self.index = None
            return

        # Build FAISS index
        embeddings_matrix = np.array(embeddings_list, dtype=np.float32)
        dim = embeddings_matrix.shape[1]
        
        # IndexIDMap over IndexFlatIP: same cosine similarity (vectors are
        # normalised), but ids are explicit so entries can be REMOVED. A plain
        # IndexFlatIP has no remove_ids, which meant a deleted SQLite row left
        # its vector trapped in the index forever, returning a ghost id that
        # get_entry() could not resolve.
        self.index = faiss.IndexIDMap(faiss.IndexFlatIP(dim))
        self.index.add_with_ids(embeddings_matrix,
                                np.array(self.corpus_ids, dtype=np.int64))
        logger.info(f"FAISS index built with {self.index.ntotal} vectors of dimension {dim}.")

    def add_vectors(self, ids: List[int], embeddings: List[List[float]]):
        """
        Append vectors without a rebuild.

        Note this will happily create an index from nothing when self.index is
        None. That is only safe if the caller has already loaded or rebuilt the
        existing index - see MemoryPipeline.add_turn, which now guarantees it.
        """
        if not embeddings:
            return
        embeddings_matrix = np.array(embeddings, dtype=np.float32)
        dim = embeddings_matrix.shape[1]
        if self.index is None:
            self.index = faiss.IndexIDMap(faiss.IndexFlatIP(dim))
        elif self.index.d != dim:
            raise ValueError(
                f"embedding dimension changed ({self.index.d} -> {dim}); "
                f"the index must be rebuilt")
        self.index.add_with_ids(embeddings_matrix, np.array(ids, dtype=np.int64))
        self.corpus_ids.extend(ids)
        logger.debug(f"Added {len(ids)} vector(s) to FAISS index. "
                     f"Total: {self.index.ntotal}.")
        # the append path is the one that runs forever: add_turn calls it once
        # per finished task and nothing else ever shrinks the index
        self._enforce_cap()

    def remove(self, ids: List[int]) -> int:
        """Drop vectors by entry id. Returns how many were removed."""
        if self.index is None or not ids:
            return 0
        try:
            n = self.index.remove_ids(np.array(list(ids), dtype=np.int64))
        except (AttributeError, RuntimeError) as e:
            logger.warning(f"This index does not support removal ({e}); "
                           f"a full rebuild is required.")
            return -1
        self.corpus_ids = [c for c in self.corpus_ids if c not in set(ids)]
        logger.info(f"Removed {n} vector(s) from the FAISS index.")
        return int(n)

    # ------------------------------------------------------------------ persistence
    def save(self, path: str) -> bool:
        """
        Write the index and its id mapping to disk. Without this the index is
        rebuilt (and every embedding re-encoded) on the first query of every
        new process.
        """
        if self.index is None or self.index.ntotal == 0:
            return False
        try:
            # write both files to temporaries first: a crash between the index
            # and its id map leaves a mismatched pair on disk
            import tempfile
            d = os.path.dirname(os.path.abspath(path)) or "."
            fd, tmp_idx = tempfile.mkstemp(dir=d); os.close(fd)
            fd, tmp_ids = tempfile.mkstemp(dir=d); os.close(fd)
            faiss.write_index(self.index, tmp_idx)
            with open(tmp_ids, "w", encoding="utf-8") as f:
                json.dump({"model": self.model_name, "ids": self.corpus_ids,
                           "count": int(self.index.ntotal)}, f)
            os.replace(tmp_idx, path)
            os.replace(tmp_ids, path + ".ids")
            logger.info(f"FAISS index saved: {self.index.ntotal} vectors -> {path}")
            return True
        except Exception as e:
            logger.warning(f"Could not save FAISS index: {e}")
            return False

    def load(self, path: str) -> bool:
        """Restore a saved index. Returns False if absent, stale or unreadable."""
        if not (os.path.exists(path) and os.path.exists(path + ".ids")):
            return False
        try:
            with open(path + ".ids", encoding="utf-8") as f:
                meta = json.load(f)
            if meta.get("model") != self.model_name:
                logger.info("Saved FAISS index was built with a different embedding "
                            "model; rebuilding.")
                return False
            index = faiss.read_index(path)
            ids = meta.get("ids", [])
            if index.ntotal != len(ids):
                logger.warning("FAISS index and id map disagree; rebuilding.")
                return False
            self.index, self.corpus_ids = index, ids
            logger.info(f"FAISS index loaded: {index.ntotal} vectors from {path}")
            return True
        except Exception as e:
            logger.warning(f"Could not load FAISS index: {e}")
            return False

    def search(self, query: str, top_k: int = 5) -> List[Tuple[int, float]]:
        """
        Searches the FAISS index and returns top_k matching IDs with their cosine similarity scores.
        """
        if not self.index or self.index.ntotal == 0:
            return []

        query_embedding = self.encode([query])
        
        k = min(top_k, self.index.ntotal)
        scores, idxs = self.index.search(query_embedding, k)
        
        results = []
        for score, idx in zip(scores[0], idxs[0]):
            if idx == -1 or score < 0.15:  # cosine similarity threshold
                continue
            # IndexIDMap returns the entry id directly; a legacy IndexFlat index
            # returns a positional offset, so fall back to corpus_ids for those
            if isinstance(self.index, faiss.IndexIDMap):
                results.append((int(idx), float(score)))
            elif 0 <= idx < len(self.corpus_ids):
                results.append((self.corpus_ids[idx], float(score)))
                
        if results:
            logger.debug(f"FAISS found {len(results)} candidates. Top score: {results[0][1]:.2f}")
        return results
