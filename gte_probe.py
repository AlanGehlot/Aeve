"""
30-second probe: does gte-modernbert embed at a SANE speed on THIS machine once torch.compile is
off? New filename on purpose — nothing you have open can overwrite it with a stale buffer.

If this prints a few seconds, the compile-off fix works and the real bench will fly (you were
running an old copy). If it's still minutes, ModernBERT is simply too slow on this CPU and gte is
not viable for your Windows-CPU clients — keep jina (pin transformers==4.48.3) or pick a
non-ModernBERT Apache code model.
"""
import time
from sentence_transformers import SentenceTransformer

NAME = "Alibaba-NLP/gte-modernbert-base"
texts = [f"def helper_{i}(a, b):\n    # small utility number {i}\n    return a + b + {i}"
         for i in range(200)]

print("loading gte-modernbert with compile OFF + eager attention ...")
try:
    m = SentenceTransformer(NAME, model_kwargs={"attn_implementation": "eager"},
                            config_kwargs={"reference_compile": False})
except TypeError:
    print("  (this sentence-transformers is old and ignores config_kwargs; setting it directly)")
    m = SentenceTransformer(NAME)

# force it off directly too, in case the kwargs were ignored — THIS is what stops the per-batch
# recompilation that makes each batch take ~170s.
try:
    m[0].auto_model.config.reference_compile = False
    print("  reference_compile =", m[0].auto_model.config.reference_compile)
except Exception as e:
    print("  (couldn't reach the config:", type(e).__name__, e, ")")
m.max_seq_length = 256
print("  max_seq_length =", m.max_seq_length, "\n")

t = time.time()
m.encode(texts, batch_size=16, show_progress_bar=True)
dt = time.time() - t
print(f"\nembedded 200 snippets in {dt:.1f}s   ({dt / 200 * 1000:.0f} ms/text)")
if dt < 30:
    print("VERDICT: FAST — the fix works. Re-run the real bench; it was a stale file before.")
else:
    print("VERDICT: SLOW — ModernBERT isn't viable on this CPU. Keep jina (pin "
          "transformers==4.48.3) or choose a non-ModernBERT Apache code embedder.")
