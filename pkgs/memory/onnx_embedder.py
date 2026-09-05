"""
ONNX Runtime code embedder — a fast, quantizable CPU backend for the code
embedder, duck-typing SentenceTransformer.encode() exactly like OllamaEmbedder
and LlamaCppEmbedder so it drops into the same routing (semantic_index /
semantic_prefilter) behind an ``onnx/`` prefix.

Why: on CPU, INT8 ONNX inference is materially faster than FP32, and running the
model IN-PROCESS removes the Ollama HTTP round-trip. This is what makes embedding
a larger function corpus per localize run affordable.

Selection (config.code_embedder), all opt-in — the default stays ``ollama/…``:
    onnx/<local_dir>     a directory holding an exported ONNX model + tokenizer
                         (prefers model_quantized.onnx / model_int8.onnx if present)
    onnx/<hf_repo_id>    a HF repo; loaded via optimum (auto-exports on first load
                         if the repo has no onnx, FP32 — quantize once for INT8)

Batching: encode() chunks into arrays (default 32) and runs one session call per
chunk — a transformer does a batch almost as cheaply as a single item, so this is
where most of the CPU win comes from. Pool = masked MEAN (jina-v2's pooling);
normalize_embeddings is honored here (unlike the Ollama backend, which relies on
the server), so cosine ranking and the cached index stay correct.

Guarded: every load path is best-effort. If onnxruntime / a tokenizer / the model
is missing, construction raises and the caller (semantic_index._get_model, wrapped
in try/except) falls back to lexical — never a hard failure.

One-time INT8 export (run on any machine with optimum installed):
    python -m memory.onnx_embedder export jinaai/jina-embeddings-v2-base-en \
        ~/.aeve/onnx/jina-v2-base-en-int8
then set  code_embedder = "onnx/<that dir>".
"""
from __future__ import annotations

import glob
import logging
import os
from typing import List, Optional

import numpy as np

logger = logging.getLogger(__name__)

#: Preference order for the ONNX file inside a local export dir — quantized first.
_ONNX_CANDIDATES = ("model_quantized.onnx", "model_int8.onnx", "model_uint8.onnx",
                    "model_optimized.onnx", "model.onnx")
_DEFAULT_BATCH = 32
_MAX_LEN = 2048        # code snippets are pre-clipped to ~2k chars upstream


def is_onnx(model_name: str) -> bool:
    return str(model_name).startswith("onnx/")


def available(model_name: str = "") -> bool:
    """True when the ONNX runtime + a tokenizer library are importable. The model
    itself is checked at load time (and any failure degrades to lexical)."""
    try:
        import onnxruntime  # noqa: F401
        import numpy        # noqa: F401
        try:
            import transformers  # noqa: F401
        except Exception:
            # optimum bundles its own; only fail if NEITHER is present
            import optimum  # noqa: F401
        return True
    except Exception:
        return False


def _mean_pool(last_hidden: np.ndarray, attention_mask: np.ndarray) -> np.ndarray:
    """Masked mean over the token axis. last_hidden: (B, T, H); mask: (B, T)."""
    mask = attention_mask.astype(np.float32)[..., None]      # (B, T, 1)
    summed = (last_hidden.astype(np.float32) * mask).sum(axis=1)   # (B, H)
    counts = np.clip(mask.sum(axis=1), 1e-9, None)               # (B, 1)
    return summed / counts


def _l2(mat: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(mat, axis=1, keepdims=True)
    n[n == 0] = 1.0
    return mat / n


class OnnxEmbedder:
    """CPU ONNX embedder. Prefer optimum's ORTModelForFeatureExtraction (handles the
    session + config); fall back to a raw onnxruntime.InferenceSession + tokenizer so
    it still works with just `onnxruntime` + `transformers` installed."""

    def __init__(self, model_name: str, batch_size: int = _DEFAULT_BATCH):
        self.model_name = str(model_name).replace("onnx/", "", 1)
        self.default_batch = max(1, int(batch_size))
        self._ort = None            # optimum ORTModel (path A)
        self._sess = None           # raw onnxruntime session (path B)
        self._sess_inputs = ()      # input names the raw session expects
        self._tok = None
        # Parallelism: a ThreadPoolExecutor sized to HALF the CPU cores runs the
        # per-batch embeds concurrently (onnxruntime sessions are thread-safe). Each
        # session then gets few intra-op threads so workers * intra ≈ all cores rather
        # than an oversubscribed cores^2.
        self._workers = max(1, (os.cpu_count() or 2) // 2)
        self._pool = None
        self._load()

    # ---- loading -------------------------------------------------------------
    def _load(self) -> None:
        target = self.model_name
        # Tokenizer (shared by both paths).
        from transformers import AutoTokenizer
        self._tok = AutoTokenizer.from_pretrained(target, trust_remote_code=True)

        # Path A: optimum ORTModel (cleanest; also supports HF-id auto-export).
        try:
            from optimum.onnxruntime import ORTModelForFeatureExtraction
            kwargs = {"trust_remote_code": True}
            fname = self._local_onnx_file(target)
            if fname:
                kwargs["file_name"] = os.path.basename(fname)
            try:
                self._ort = ORTModelForFeatureExtraction.from_pretrained(target, **kwargs)
            except Exception:
                # HF id with no onnx yet -> export FP32 on the fly (INT8 needs the
                # export helper, but FP32 in-process still beats the HTTP hop).
                self._ort = ORTModelForFeatureExtraction.from_pretrained(
                    target, export=True, trust_remote_code=True)
            logger.info(f"onnx embedder: loaded via optimum ORTModel ({target}).")
            return
        except Exception as ex:
            logger.info(f"onnx embedder: optimum path unavailable ({ex}); trying raw "
                        f"onnxruntime session.")

        # Path B: raw onnxruntime session over a local .onnx file.
        onnx_path = self._local_onnx_file(target)
        if not onnx_path:
            raise RuntimeError(
                f"onnx embedder: no ONNX model found for '{target}'. Point "
                f"code_embedder at a directory containing an exported model "
                f"(see `python -m memory.onnx_embedder export …`).")
        import onnxruntime as ort
        so = ort.SessionOptions()
        # Outer parallelism is the ThreadPoolExecutor (self._workers ≈ cores/2), so keep
        # each session's intra-op threads small: workers * intra ≈ total cores.
        _cpu = os.cpu_count() or 2
        so.intra_op_num_threads = max(1, _cpu // self._workers)
        so.inter_op_num_threads = 1
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self._sess = ort.InferenceSession(onnx_path, sess_options=so,
                                          providers=["CPUExecutionProvider"])
        self._sess_inputs = tuple(i.name for i in self._sess.get_inputs())
        logger.info(f"onnx embedder: loaded raw session {os.path.basename(onnx_path)} "
                    f"(inputs={self._sess_inputs}).")

    @staticmethod
    def _local_onnx_file(target: str) -> Optional[str]:
        if not os.path.isdir(target):
            return None
        for cand in _ONNX_CANDIDATES:
            p = os.path.join(target, cand)
            if os.path.isfile(p):
                return p
        hits = sorted(glob.glob(os.path.join(target, "*.onnx")))
        return hits[0] if hits else None

    # ---- inference -----------------------------------------------------------
    def _embed_batch(self, texts: List[str]) -> np.ndarray:
        enc = self._tok(texts, padding=True, truncation=True, max_length=_MAX_LEN,
                        return_tensors="np")
        mask = np.asarray(enc["attention_mask"])
        if self._ort is not None:
            # optimum returns a ModelOutput; last_hidden_state is (B, T, H).
            import torch  # optimum models expect torch tensors
            feeds = {k: torch.as_tensor(np.asarray(v)) for k, v in enc.items()}
            out = self._ort(**feeds)
            last_hidden = np.asarray(out.last_hidden_state.detach().cpu().numpy()
                                     if hasattr(out.last_hidden_state, "detach")
                                     else out.last_hidden_state)
        else:
            feeds = {name: np.asarray(enc[name]) for name in self._sess_inputs
                     if name in enc}
            outs = self._sess.run(None, feeds)
            last_hidden = np.asarray(outs[0])          # first output = token embeddings
        if last_hidden.ndim == 2:                      # model already returns a pooled vec
            return last_hidden
        return _mean_pool(last_hidden, mask)

    def _get_pool(self):
        if self._pool is None:
            from concurrent.futures import ThreadPoolExecutor
            self._pool = ThreadPoolExecutor(max_workers=self._workers,
                                            thread_name_prefix="onnx-embed")
        return self._pool

    def encode(self, sentences, show_progress_bar: bool = False,
               batch_size: Optional[int] = None, normalize_embeddings: bool = False,
               **kwargs) -> np.ndarray:
        """Duck-types SentenceTransformer.encode(). Chunks into batches and embeds them
        CONCURRENTLY on a ThreadPoolExecutor sized to half the CPU cores; masked-mean-
        pools each; and — unlike the Ollama backend — HONORS normalize_embeddings so
        cosine ranking is correct without a server default."""
        if isinstance(sentences, str):
            sentences = [sentences]
        sentences = list(sentences)
        if not sentences:
            return np.zeros((0, 0), dtype=np.float32)
        bs = max(1, int(batch_size or self.default_batch))
        chunks = [sentences[i:i + bs] for i in range(0, len(sentences), bs)]
        if len(chunks) <= 1:
            mats = [self._embed_batch(chunks[0])]              # one batch: skip the pool
        else:
            mats = list(self._get_pool().map(self._embed_batch, chunks))  # order preserved
        mat = np.concatenate(mats, axis=0).astype(np.float32)
        if normalize_embeddings:
            mat = _l2(mat)
        return mat


# --------------------------------------------------------------------------- #
# One-time export + INT8 quantization helper (needs `optimum[onnxruntime]`).
# --------------------------------------------------------------------------- #
def export_int8(model_id: str, out_dir: str, trust_remote_code: bool = True) -> str:
    """Produce an INT8 ONNX embedder for `model_id` in `out_dir`, then set
    code_embedder = "onnx/<out_dir>". Strategy, most robust first:

      1. Download the repo's OFFICIAL ONNX (Jina ships one for jina-v2) and dynamically
         quantize it to INT8 with onnxruntime — needs NO torch, and dodges the custom
         ALiBi-architecture export that trips optimum on jina-v2.
      2. Fall back to an optimum export (needs torch + optimum) only when the repo has
         no ONNX, then quantize.

    Deps: pip install onnx onnxruntime sympy huggingface_hub transformers
          (plus optimum[onnxruntime] torch ONLY if the fallback path is taken)."""
    _os = os
    _os.makedirs(out_dir, exist_ok=True)
    from transformers import AutoTokenizer
    AutoTokenizer.from_pretrained(model_id, trust_remote_code=trust_remote_code
                                  ).save_pretrained(out_dir)

    fp32 = _os.path.join(out_dir, "model.onnx")
    official: list = []
    try:
        from huggingface_hub import list_repo_files
        official = [f for f in list_repo_files(model_id) if f.endswith(".onnx")]
    except Exception as e:
        logger.info(f"onnx export: repo listing failed ({e}); will try optimum export.")

    if official:
        import shutil as _sh
        from huggingface_hub import hf_hub_download, list_repo_files
        pick = next((f for f in official if _os.path.basename(f) == "model.onnx"),
                    official[0])
        logger.info(f"onnx export: downloading official ONNX '{pick}' (no torch needed)…")
        _sh.copy(hf_hub_download(model_id, pick), fp32)
        base = _os.path.dirname(pick)                 # pull any external-data blobs too
        try:
            for f in list_repo_files(model_id):
                if f.startswith(base) and (f.endswith(".onnx_data") or f.endswith(".data")):
                    _sh.copy(hf_hub_download(model_id, f),
                             _os.path.join(out_dir, _os.path.basename(f)))
        except Exception:
            pass
    else:
        logger.info("onnx export: no official ONNX in the repo; exporting via optimum "
                    "(needs torch + optimum)…")
        from optimum.onnxruntime import ORTModelForFeatureExtraction
        ORTModelForFeatureExtraction.from_pretrained(
            model_id, export=True, trust_remote_code=trust_remote_code
        ).save_pretrained(out_dir)
        fp32 = _os.path.join(out_dir, "model.onnx")

    qout = _os.path.join(out_dir, "model_quantized.onnx")
    logger.info("onnx export: dynamic INT8 quantization…")
    # `onnx` is a separate package from `onnxruntime`, and the quantizer imports
    # it. Installing only onnxruntime gets you all the way to this line before a
    # bare ModuleNotFoundError -- after the FP32 download and export have
    # already been paid for. Say what to install instead.
    try:
        from onnxruntime.quantization import quantize_dynamic, QuantType
    except ModuleNotFoundError as e:
        raise SystemExit(
            f"INT8 quantization needs the `onnx` package as well as "
            f"`onnxruntime` (missing: {e.name}).\n"
            f"    pip install onnx onnxruntime\n"
            f"The FP32 model is already exported to {out_dir}, so re-running "
            f"this command after installing will only redo the quantization."
        ) from e
    quantize_dynamic(fp32, qout, weight_type=QuantType.QInt8)
    logger.info(f"onnx export: done -> {out_dir} "
                f"(set code_embedder = 'onnx/{out_dir}').")
    return out_dir


if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO)
    if len(sys.argv) >= 4 and sys.argv[1] == "export":
        export_int8(sys.argv[2], sys.argv[3])
    else:
        print("usage: python -m memory.onnx_embedder export <hf_model_id> <out_dir>")
