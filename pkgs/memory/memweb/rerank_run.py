"""Embed the store with a small local encoder, then rerank the pool.

Run on the machine that has the model. Two phases, and they want DIFFERENT
hardware, which is the whole reason the device choice is dynamic rather than a
flag set once:

  * EMBED, at write time -- ten thousand short strings in one go. Large
    batches, and the GPU wins by a wide margin.
  * QUERY, at read time -- ONE short sentence per question. A single 190-word
    forward pass is far too small to cover a kernel launch and a host-to-device
    copy, so the CPU is routinely faster. Sending it to the GPU because a GPU
    exists is the mistake this file is written to avoid.

So both devices are kept live and each call is routed by how much work it is.
The crossover is not guessed: it is timed on the actual machine at startup.

  python rerank_run.py store10k                  # auto
  python rerank_run.py store10k --device cpu     # force
  python rerank_run.py store10k --model D:\\path\\to\\all-MiniLM-L6-v2
"""
import argparse
import json
import os
import sys
import time

import fts
import memarch

DEFAULT_MODEL = "sentence-transformers/all-MiniLM-L6-v2"


class Encoder:
    """all-MiniLM-L6-v2 with a device policy that follows the batch."""

    def __init__(self, model_name=DEFAULT_MODEL, device="auto", quiet=False):
        from sentence_transformers import SentenceTransformer
        import torch
        self.torch = torch
        self.quiet = quiet

        self.gpu = None
        if device == "auto":
            if torch.cuda.is_available():
                #: ROCm builds of torch also report themselves as cuda, so
                #: this covers both vendor/cuda and vendor/rocm.
                self.gpu = "cuda"
            elif getattr(torch.backends, "mps", None) and \
                    torch.backends.mps.is_available():
                self.gpu = "mps"
        elif device != "cpu":
            self.gpu = device

        if self.gpu is None:
            #: say WHY, loudly. A silent fall back to CPU is how a 6-minute
            #: embed gets mistaken for the model being slow.
            print("  [encoder] no GPU visible to torch "
                  "(torch %s, cuda build %s, cuda.is_available %s)"
                  % (torch.__version__,
                     getattr(torch.version, "cuda", None),
                     torch.cuda.is_available()))
            print("  [encoder] a CPU-only torch build cannot see your GPU -- "
                  "reinstall from the CUDA/ROCm index if you want it used")
        self.cpu_model = SentenceTransformer(model_name, device="cpu")
        #: 256 word pieces is the model's own truncation point. Setting it
        #: explicitly means the limit is visible here instead of being applied
        #: silently inside the encoder.
        self.cpu_model.max_seq_length = 256
        self.gpu_model = None
        if self.gpu:
            try:
                self.gpu_model = SentenceTransformer(model_name,
                                                     device=self.gpu)
                self.gpu_model.max_seq_length = 256
            except Exception as e:
                self._say("GPU load failed (%s) -- CPU only" % str(e)[:80])
                self.gpu = None

        self.threshold = 1 << 30       # CPU for everything until calibrated
        self.used = {"cpu": 0, "gpu": 0}
        if self.gpu_model is not None:
            self.calibrate()

    def _say(self, msg):
        if not self.quiet:
            print("  [encoder] %s" % msg)

    def _time(self, model, texts, reps=3):
        model.encode(texts, batch_size=len(texts), show_progress_bar=False)
        t0 = time.time()
        for _ in range(reps):
            model.encode(texts, batch_size=len(texts),
                         show_progress_bar=False)
        return (time.time() - t0) / reps

    def calibrate(self, probe="the build runner fell behind under the load"):
        """Time both devices at several batch sizes and take the crossover."""
        self.threshold = 1 << 30
        cross = None
        for n in (1, 4, 16, 64, 256):
            texts = [probe] * n
            c = self._time(self.cpu_model, texts)
            g = self._time(self.gpu_model, texts)
            self._say("batch %-4d cpu %7.1f ms   %s %7.1f ms"
                      % (n, c * 1000, self.gpu, g * 1000))
            if cross is None and g < c:
                cross = n
        self.threshold = cross if cross is not None else (1 << 30)
        self._say("crossover: batches of %s and up go to %s"
                  % (self.threshold if cross else "never", self.gpu or "cpu"))
        return self.threshold

    def __call__(self, texts, batch_size=256):
        texts = list(texts)
        on_gpu = self.gpu_model is not None and len(texts) >= self.threshold
        while True:
            model = self.gpu_model if on_gpu else self.cpu_model
            try:
                v = model.encode(texts, batch_size=batch_size,
                                 show_progress_bar=False,
                                 convert_to_numpy=True,
                                 normalize_embeddings=True)
                self.used["gpu" if on_gpu else "cpu"] += len(texts)
                return v
            except Exception as e:
                #: OUT OF MEMORY IS NOT FATAL. Halve the batch, and if that is
                #: already small, give this call to the CPU. A run that dies
                #: two thirds of the way through embedding a store is worse
                #: than one that finishes slowly.
                oom = "out of memory" in str(e).lower() or \
                      e.__class__.__name__ == "OutOfMemoryError"
                if not oom or not on_gpu:
                    raise
                if batch_size > 8:
                    batch_size //= 2
                    self._say("OOM -- retrying at batch %d" % batch_size)
                    if hasattr(self.torch, "cuda"):
                        try:
                            self.torch.cuda.empty_cache()
                        except Exception:
                            pass
                else:
                    self._say("OOM at batch 8 -- this call goes to the CPU")
                    on_gpu = False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("store", nargs="?", default="store10k")
    ap.add_argument("--flat", default="mem10k")
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--device", default="auto")
    ap.add_argument("--eval", default="eval_data.json")
    args = ap.parse_args()

    print("loading store %s ..." % args.store)
    st = memarch.Store.load(args.store)
    print("  %d memories" % len(st.records))

    print("loading encoder ...")
    enc = Encoder(args.model, device=args.device)
    st.encoder = enc

    print("embedding %d memories (payload is nouns + tags + text, cut to "
          "%d words) ..." % (len(st.records), st.EMBED_WORDS))
    t0 = time.time()
    n = st.embed_all()
    dt = time.time() - t0
    print("  %d vectors in %.1f s  (%.2f ms each)" % (n, dt, 1000 * dt / n))
    print("  routed: %d strings on gpu, %d on cpu"
          % (enc.used["gpu"], enc.used["cpu"]))
    st.save(args.store)
    print("  saved to %s/_vectors.json" % args.store)

    ED = json.load(open(args.eval))
    db = fts.build(args.flat, os.path.join(os.getcwd(), "rr.fts"))

    for title, qk, rk in (("PURE VAGUE", "mem10k_q_vague",
                           "mem10k_require_vague"),
                          ("ANCHORED", "mem10k_q_anchored",
                           "mem10k_require_anchored")):
        #: SWEEP THE WINDOW. The reranker is being asked to sort the pool
        #: retrieval guarantees, not to re-retrieve; how wide that pool is
        #: allowed to be is the parameter that decides whether it helps.
        WINDOWS = [5, 10, 20, 50, 100]
        before, qt = [], []
        after = {w: [] for w in WINDOWS}
        cached = []
        for q, gold in ED[qk]:
            rows = st.retrieve(
                q, bridge_terms=ED["mem10k_bridge"].get(gold, []),
                require=ED[rk].get(gold) or [], fts_db=db,
                keep=len(st.records), topic_channel=True,
                folder_channel=True, attr_w=0.5, follow=None)
            ids = [r for r, _ in rows]
            before.append(ids.index(gold) + 1 if gold in ids else None)
            cached.append((q, gold, rows))
        for w in WINDOWS:
            for q, gold, rows in cached:
                t0 = time.time()
                rr = st.rerank(q, rows, window=w)
                qt.append(time.time() - t0)
                ids2 = [r for r, _ in rr]
                after[w].append(ids2.index(gold) + 1 if gold in ids2 else None)

        def row(label, pos):
            got = [p for p in pos if p]
            n = len(pos)
            return ("%-16s %8s %10s %9s %9s %9s"
                    % (label, "%d/%d" % (len(got), n),
                       max(got) if len(got) == n else "-",
                       "%d/%d" % (sum(1 for p in got if p == 1), n),
                       "%d/%d" % (sum(1 for p in got if p <= 5), n),
                       "%d/%d" % (sum(1 for p in got if p <= 10), n)))

        print()
        print("=== %s" % title)
        print("%-16s %8s %10s %9s %9s %9s"
              % ("", "presence", "pool100%", "top-1", "top-5", "top-10"))
        print(row("retrieval", before))
        for w in WINDOWS:
            print(row("+ rerank w=%d" % w, after[w]))
        print("  rerank cost %.1f ms per question (1 encode + dot products)"
              % (1000 * sum(qt) / len(qt)))
        print("  routed so far: gpu %d, cpu %d"
              % (enc.used["gpu"], enc.used["cpu"]))


if __name__ == "__main__":
    main()
