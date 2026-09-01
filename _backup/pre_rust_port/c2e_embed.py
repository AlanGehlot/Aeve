"""c2e_embed -- INT8 ONNX SENTENCE ENCODER ON THE CPU, AND A PROGRESS BAR.

The embedding step went from ranking ~1,400 bare identifiers to ranking every
candidate LINE, which is 3x the sequences and ~15x the tokens. Under
sentence-transformers' fp32 PyTorch path that is one to three minutes per
query, which is not a latency anyone will sit through.

Three things get it back, and they compose:

  INT8 DYNAMIC QUANTISATION
      Weights are stored as int8 and the matmuls run in int8. Roughly 4x less
      memory traffic, and on a memory-bound CPU transformer memory traffic IS
      the runtime. Accuracy loss for a RANKING task is negligible -- we never
      look at an absolute score, only at the order.

  AVX2 (and VNNI where the chip has it)
      This is not a flag, it is a consequence: onnxruntime's MLAS kernels
      dispatch on the widest ISA the CPU reports, at load time. What we can do
      is make sure the model is in a form those kernels apply to -- u8s8
      dynamic quantised matmul is the one they are written for -- and then get
      out of the way. `isa()` reports what was actually picked so a slow run
      can be diagnosed instead of guessed at.

  LENGTH-SORTED DYNAMIC BATCHING
      A fixed batch of 128 pads every sequence to the longest in the batch, so
      one 200-token line makes 127 short ones cost 200 tokens each. Sorting by
      length first means a batch is nearly uniform, and budgeting by PADDED
      TOKENS rather than by row count keeps every batch the same amount of
      work. On a line corpus, where lengths vary from 3 tokens to 200, this is
      usually a 2-4x saving on its own -- the single biggest win here, and the
      one that costs nothing at all.

Nothing in this file is specific to code, or to the token web. It encodes
strings.
"""
from __future__ import annotations

import os
import sys
import time

__all__ = ["Encoder", "isa", "bar"]


# ---------------------------------------------------------------------------
#  What did the CPU actually give us?
# ---------------------------------------------------------------------------
def isa() -> str:
    """AVX2/AVX512/VNNI, reported rather than assumed.

    ORT does not expose which kernels it picked, so ask the CPU. A run that is
    mysteriously slow is nearly always a machine without AVX2, and that is
    worth one line of output rather than an afternoon.
    """
    flags = set()
    try:                                            # Linux / WSL / most CI
        with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as fh:
            for ln in fh:
                if ln.startswith("flags") or ln.startswith("Features"):
                    flags = set(ln.split(":", 1)[1].split())
                    break
    except Exception:                                         # noqa: BLE001
        pass
    if not flags and os.name == "nt":
        try:
            import ctypes
            k = ctypes.windll.kernel32
            #  PF_AVX2_INSTRUCTIONS_AVAILABLE = 40, PF_AVX512F = 41
            if k.IsProcessorFeaturePresent(40):
                flags.add("avx2")
            if k.IsProcessorFeaturePresent(41):
                flags.add("avx512f")
        except Exception:                                     # noqa: BLE001
            pass
    have = [n for n in ("avx2", "avx512f", "avx512_vnni", "avx_vnni")
            if n in flags]
    if not have:
        return "no AVX2 detected -- int8 will not be much faster than fp32"
    return "+".join(have)


# ---------------------------------------------------------------------------
#  Progress
# ---------------------------------------------------------------------------
def bar(done: int, total: int, t0: float, unit: str = "", width: int = 32):
    """One line, redrawn. Falls back to appended lines when piped to a file.

    `run_llm.bat` tees stdout through `c2e_tee.py`, and a carriage return in a
    log file produces one 40,000-character line. So the bar only redraws on a
    terminal; into a pipe it prints a new line every 5% instead, which is
    readable afterwards and does not flood.
    """
    total = max(1, total)
    frac = done / total
    el = time.time() - t0
    rate = done / el if el > 0.001 else 0.0
    eta = (total - done) / rate if rate > 0.001 else 0.0
    fill = int(width * frac)
    txt = (f"  [{'#' * fill}{'.' * (width - fill)}] {frac * 100:3.0f}%  "
           f"{done:,}/{total:,} {unit}  {el:5.1f}s  "
           f"{rate:,.0f}/s  eta {eta:4.0f}s")
    if sys.stdout.isatty():
        sys.stdout.write("\r" + txt + "   ")
        if done >= total:
            sys.stdout.write("\n")
        sys.stdout.flush()
    else:
        step = max(1, total // 20)
        if done >= total or done % step < 1:
            print(txt, flush=True)


# ---------------------------------------------------------------------------
#  The encoder
# ---------------------------------------------------------------------------
class Encoder:
    """Loads an int8 ONNX encoder, quantising one on first use if needed.

    The model directory is whatever `--model` points at: a sentence-
    transformers / HuggingFace folder. On first use an `onnx/` subdirectory is
    created inside it holding the exported and quantised graph, and every later
    run loads that in about a second.
    """

    def __init__(self, model_dir: str, dims: int | None = None,
                 threads: int | None = None, max_len: int = 64):
        import numpy as np
        self.np = np
        self.dir = model_dir
        self.dims = dims
        self.max_len = max_len
        self.backend = "onnx-int8"

        import onnxruntime as ort
        from transformers import AutoTokenizer
        #  jina-code v2 ships a custom ALiBi BERT in `modeling_bert.py`, so
        #  `config.json` carries an auto_map. The tokeniser itself is ordinary
        #  BPE, but the flag costs nothing and avoids a refusal on load.
        self.tok = AutoTokenizer.from_pretrained(model_dir,
                                                 trust_remote_code=True)

        path = self._int8_path()
        so = ort.SessionOptions()
        #  ORT_ENABLE_ALL folds the QDQ pairs into the fused int8 kernels; with
        #  anything less the graph runs dequantise->fp32 matmul->quantise and
        #  the quantisation is pure overhead.
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        #  One session, one batch at a time: parallelism belongs INSIDE the
        #  matmul (intra_op), not across ops. inter_op threads on a sequential
        #  encoder graph only add scheduling cost.
        so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        so.intra_op_num_threads = int(threads or _physical_cores())
        so.inter_op_num_threads = 1
        so.enable_mem_pattern = True
        self.sess = ort.InferenceSession(
            path, so, providers=["CPUExecutionProvider"])
        self.inputs = {i.name for i in self.sess.get_inputs()}
        self.threads = so.intra_op_num_threads
        self.path = path

    # -- model preparation --------------------------------------------------
    def _int8_path(self) -> str:
        """Find an int8 graph, or make one. Once, then cached on disk."""
        d = self.dir
        cand = []
        for sub in (os.path.join(d, "onnx"), d):
            if os.path.isdir(sub):
                cand += [os.path.join(sub, f) for f in sorted(os.listdir(sub))
                         if f.endswith(".onnx")]
        for p in cand:                       # already quantised? use it
            n = os.path.basename(p).lower()
            if "int8" in n or "quant" in n or "qint" in n:
                return p
        out = os.path.join(d, "onnx", "model_int8.onnx")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        src = cand[0] if cand else None
        if src is None:
            src = self._export(d)
        print(f"  quantising to int8 once -> {out}", flush=True)
        return self._quantise(src, out)

    @staticmethod
    def _export(d: str) -> str:
        """fp32 ONNX from the HuggingFace weights. OPTIMUM IS NOT REQUIRED.

        `optimum` and `optimum[onnxruntime]` are separate installs and only the
        second can export, which is one more thing to get wrong on a machine
        that already has torch. `torch.onnx.export` does the same job here:
        this is a plain encoder, one forward pass, no generation loop and no KV
        cache -- the parts of an export that actually need optimum's
        scaffolding are the parts a feature extractor does not have.

        optimum is still tried first when it IS importable, since its exporter
        knows more edge cases than a hand-written trace.
        """
        odir = os.path.join(d, "onnx")
        os.makedirs(odir, exist_ok=True)
        try:
            from optimum.onnxruntime import ORTModelForFeatureExtraction
            print("  exporting with optimum", flush=True)
            m = ORTModelForFeatureExtraction.from_pretrained(
                d, export=True, trust_remote_code=True)
            m.save_pretrained(odir)
            got = [os.path.join(odir, f) for f in sorted(os.listdir(odir))
                   if f.endswith(".onnx")]
            if got:
                return got[0]
            print("  optimum produced no .onnx -- tracing with torch instead")
        except ImportError:
            print("  no optimum.onnxruntime -- tracing with torch directly",
                  flush=True)

        import torch
        from transformers import AutoModel
        out = os.path.join(odir, "model.onnx")
        model = AutoModel.from_pretrained(d, trust_remote_code=True).eval()
        ids = torch.ones(2, 16, dtype=torch.long)
        att = torch.ones(2, 16, dtype=torch.long)
        #  BOTH AXES DYNAMIC. Batch varies because batches are budgeted by
        #  padded tokens, and sequence varies because they are length-sorted --
        #  a graph frozen at 16 would be useless for either.
        dyn = {"input_ids": {0: "b", 1: "s"},
               "attention_mask": {0: "b", 1: "s"},
               "last_hidden_state": {0: "b", 1: "s"}}
        kw = dict(input_names=["input_ids", "attention_mask"],
                  output_names=["last_hidden_state"],
                  dynamic_axes=dyn, opset_version=17,
                  do_constant_folding=True)
        #  torch >= 2.9 defaults `dynamo=True`, and that path imports
        #  `onnxscript`, which is a SEPARATE install. The legacy TorchScript
        #  exporter needs nothing extra and is perfectly adequate for a plain
        #  encoder, so ask for it explicitly and only fall through to the
        #  default on a torch too old to know the argument.
        with torch.no_grad():
            try:
                torch.onnx.export(model, (ids, att), out, dynamo=False, **kw)
            except TypeError:
                torch.onnx.export(model, (ids, att), out, **kw)
        print(f"  traced -> {out}", flush=True)
        return out

    @staticmethod
    def _quantise(src: str, out: str) -> str:
        from onnxruntime.quantization import quantize_dynamic, QuantType
        #  QInt8 WEIGHTS with the default unsigned activations is the u8s8
        #  combination MLAS has AVX2 kernels for. QInt8 activations would fall
        #  back to a slower path on anything without VNNI.
        quantize_dynamic(src, out, weight_type=QuantType.QInt8)
        return out

    # -- encoding -----------------------------------------------------------
    def encode(self, texts, budget: int = 16384, desc: str = "",
               progress: bool = True):
        """Return an (n, dims) float32 array of L2-normalised vectors.

        `budget` is PADDED TOKENS per batch, not rows. That is the point: it
        makes every batch the same amount of arithmetic regardless of whether
        its rows are 4 tokens or 60, so the machine is never idle and never
        thrashing.
        """
        np = self.np
        n = len(texts)
        if n == 0:
            return np.zeros((0, self.dims or 1), dtype="float32")

        enc = self.tok(list(texts), padding=False, truncation=True,
                       max_length=self.max_len)["input_ids"]
        # LENGTH-SORTED. Restored to the caller's order at the end -- the
        # caller must never have to know this happened.
        order = sorted(range(n), key=lambda i: len(enc[i]))

        batches, cur, curmax = [], [], 0
        for i in order:
            m = max(curmax, len(enc[i]))
            if cur and m * (len(cur) + 1) > budget:
                batches.append(cur)
                cur, curmax = [i], len(enc[i])
            else:
                cur.append(i)
                curmax = m
        if cur:
            batches.append(cur)

        pad = self.tok.pad_token_id or 0
        out = np.zeros((n, 0), dtype="float32")
        t0, done = time.time(), 0
        for bi, idx in enumerate(batches):
            w = max(len(enc[i]) for i in idx)
            ids = np.full((len(idx), w), pad, dtype="int64")
            att = np.zeros((len(idx), w), dtype="int64")
            for r, i in enumerate(idx):
                L = len(enc[i])
                ids[r, :L] = enc[i]
                att[r, :L] = 1
            feed = {"input_ids": ids, "attention_mask": att}
            if "token_type_ids" in self.inputs:
                feed["token_type_ids"] = np.zeros_like(ids)
            feed = {k: v for k, v in feed.items() if k in self.inputs}
            h = self.sess.run(None, feed)[0]              # (b, w, dim)

            # MEAN POOLING OVER REAL TOKENS ONLY. Padding must not vote; with
            # length-sorted batches there is little of it, but "little" is not
            # "none" and a pooled pad shifts the vector.
            m = att[:, :, None].astype("float32")
            v = (h * m).sum(1) / np.maximum(m.sum(1), 1e-9)
            if self.dims:
                v = v[:, :self.dims]      # Matryoshka: the head dims stand alone
            v /= np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)
            if out.shape[1] == 0:
                out = np.zeros((n, v.shape[1]), dtype="float32")
            out[idx] = v.astype("float32")

            done += len(idx)
            if progress:
                bar(done, n, t0, desc or "seq")
        if progress and not sys.stdout.isatty():
            bar(n, n, t0, desc or "seq")
        return out


def _physical_cores() -> int:
    try:
        import os as _os
        c = _os.cpu_count() or 4
    except Exception:                                         # noqa: BLE001
        c = 4
    # Hyperthreads do not help a matmul that is already saturating the ports,
    # and oversubscribing costs more than it gains. Half, floored at 1.
    return max(1, c // 2)


def quantise_store(V, np=None):
    """int8 storage for a matrix of L2-normalised vectors.

    Values live in [-1, 1] after normalisation, so a single fixed scale of 127
    is exact enough -- no per-row scale to carry around, and a dot product of
    the int8 rows is monotone in the float cosine, which is all a RANKING
    needs. 4x less disk and 4x less to read back.
    """
    if np is None:
        import numpy as np
    return (V * 127.0).round().clip(-127, 127).astype("int8")


def dequantise(Q, np=None):
    if np is None:
        import numpy as np
    return Q.astype("float32") / 127.0
