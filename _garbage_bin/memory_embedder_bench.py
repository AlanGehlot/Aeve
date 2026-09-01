"""
INTENSIVE + AT-SCALE embedder bake-off for Aeve MEMORY retrieval.

Reuses bench_memory_eval.py's grounded corpus (16 real bug-fix memories + 12 HARD-NEGATIVE
distractors + N filler) and its 35 flavored queries (precise / vibecoder / paraphrase).

Two things this measures that the small run couldn't:
  1. SEMANTIC-ONLY ranking quality — recall@1/10/50/150 + MRR + per-query latency.
  2. POOL RECALL@150 — THE production metric. The prefilter only runs above 800 memories and
     hands the LLM selector the top ~150 (prefilter_k) of keyword ∪ semantic (RRF-fused). What
     gates the final answer is whether the RIGHT memory reaches that 150, not the fine ranking —
     the selector re-reads the whole pool. So at scale (2k-3k memories, 150 = a thin slice) the
     question is: does a weak embedder drop targets OUT of the pool while a strong one holds them?

    python memory_embedder_bench.py [n_filler=2000]

Runtime note: embedding 2000+ docs per model is the one-time (cached-in-prod) cost; gemma on CPU
is the slow part (a few minutes). Per-query latency is the q_ms column. gemma self-skips if its
gated download isn't set up.
"""
import os, sys, re, time, numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_memory_eval as base
from sentence_transformers import SentenceTransformer

N_FILLER = int(sys.argv[1]) if len(sys.argv) > 1 else 2000
PREFILTER_K = 150                       # production memory_prefilter_k

def plain(x):    return x
def arctic_q(x): return "Represent this sentence for searching relevant passages: " + x
def gemma_q(x):  return "task: search result | query: " + x
def gemma_d(x):  return "title: none | text: " + x
#   label,        hf name,                                 query_fmt,  doc_fmt
MODELS = [
    ("MiniLM",     "all-MiniLM-L6-v2",                      plain,      plain),
    ("arctic-xs",  "Snowflake/snowflake-arctic-embed-xs",   arctic_q,   plain),
    ("arctic-m",   "Snowflake/snowflake-arctic-embed-m",    arctic_q,   plain),
    ("gemma-300m", "google/embeddinggemma-300m",            gemma_q,    gemma_d),
]
FLAVOURS = ["precise", "vibecoder", "paraphrase"]
KS = (1, 10, 50, 150)

rows, key_to_id = base.build_corpus(N_FILLER)
docs = [f"{r['summary']} {r['tags']} {r['raw_content']}" for r in rows]
ids  = [r["id"] for r in rows]
QUERIES = base.QUERIES

def words(s): return set(re.findall(r"[a-z]{3,}", s.lower()))
docw = [words(d) for d in docs]
def kw_rank(q):
    qw = words(q)
    return sorted(range(len(docs)), key=lambda p: -len(qw & docw[p]))

def pos_of(order_positions, gt_id):
    """0-based rank of the ground-truth id within an ordering of corpus positions."""
    for r, p in enumerate(order_positions):
        if ids[p] == gt_id:
            return r
    return len(order_positions)

def rrf(*orders, k=60):
    """Reciprocal-rank fusion of several position-orderings -> one fused position-ordering."""
    sc = {}
    for order in orders:
        for r, p in enumerate(order):
            sc[p] = sc.get(p, 0.0) + 1.0 / (k + r + 1)
    return [p for p, _ in sorted(sc.items(), key=lambda x: -x[1])]

def blank(): return {**{k: 0 for k in KS}, "mrr": 0.0, "n": 0}
def add(a, pos):
    a["n"] += 1; a["mrr"] += 1.0 / (pos + 1)
    for k in KS:
        if pos < k: a[k] += 1

n_conv = len({r["conversation_id"] for r in rows})
print(f"corpus: {len(rows)} memories (16 targets + 12 hard-negative distractors + {N_FILLER} "
      f"filler), {n_conv} conversations")
print(f"prefilter cap = {PREFILTER_K}  ({PREFILTER_K/len(rows):.0%} of corpus — "
      f"{'selective' if PREFILTER_K < len(rows) else 'NOT selective, everything passes'})")
print(f"queries: {len(QUERIES)} (precise {sum(f=='precise' for _,_,f in QUERIES)} / "
      f"vibecoder {sum(f=='vibecoder' for _,_,f in QUERIES)} / "
      f"paraphrase {sum(f=='paraphrase' for _,_,f in QUERIES)})\n")

# keyword orders (model-independent) — reused as the FTS side of the fused pool
kw_orders = [kw_rank(t) for t, _, _ in QUERIES]

sem_stats, pool_stats, qms_of = {}, {}, {}

# keyword-only baseline
kv = blank(); kf = {f: blank() for f in FLAVOURS}
for (t, key, flav), ko in zip(QUERIES, kw_orders):
    p = pos_of(ko, key_to_id[key]); add(kv, p); add(kf[flav], p)
sem_stats["keyword"] = (kv, kf); qms_of["keyword"] = 0.0
pool_stats["keyword (only)"] = (kv, kf)      # keyword pool == keyword ranking

for label, name, qf, df in MODELS:
    print(f"  loading + embedding {label} ({name}) ...")
    try:
        m = SentenceTransformer(name)
        D = m.encode([df(d) for d in docs], normalize_embeddings=True,
                     show_progress_bar=len(docs) > 500)
    except Exception as e:
        print(f"    SKIP {label}: {type(e).__name__}: {str(e)[:120]}")
        if "gemma" in label:
            print("    (gemma is gated: accept license on HF + `huggingface-cli login`, then "
                  "`pip install -U sentence-transformers transformers`.)")
        continue
    sv = blank(); sfl = {f: blank() for f in FLAVOURS}
    pv = blank(); pfl = {f: blank() for f in FLAVOURS}
    tms = 0.0
    for i, (t, key, flav) in enumerate(QUERIES):
        gt = key_to_id[key]
        t0 = time.perf_counter()
        qv = m.encode([qf(t)], normalize_embeddings=True)[0]
        sem_order = list(np.argsort(-(D @ qv)))
        tms += (time.perf_counter() - t0) * 1000
        add(sv, pos_of(sem_order, gt)); add(sfl[flav], pos_of(sem_order, gt))
        fused = rrf(kw_orders[i], sem_order)         # production pool = keyword ∪ semantic
        add(pv, pos_of(fused, gt)); add(pfl[flav], pos_of(fused, gt))
    sem_stats[label] = (sv, sfl); pool_stats[f"+{label}"] = (pv, pfl); qms_of[label] = tms / len(QUERIES)

sem_order_out = [m for m in ["keyword", "MiniLM", "arctic-xs", "arctic-m", "gemma-300m"] if m in sem_stats]
print(f"\nSEMANTIC-ONLY ranking quality")
print(f"{'method':<12}{'R@1':>7}{'R@10':>7}{'R@50':>7}{'R@150':>7}{'MRR':>8}{'q_ms':>8}")
for mth in sem_order_out:
    ov, _ = sem_stats[mth]; N = ov["n"]
    print(f"{mth:<12}{ov[1]/N:>7.2f}{ov[10]/N:>7.2f}{ov[50]/N:>7.2f}{ov[150]/N:>7.2f}"
          f"{ov['mrr']/N:>8.3f}{qms_of[mth]:>8.1f}")

print(f"\nPOOL RECALL@{PREFILTER_K} — the production metric (keyword ∪ semantic, RRF, cap {PREFILTER_K};")
print(f"                   the LLM selector then reads this pool). = did the RIGHT memory reach it?")
print(f"{'pool':<16}{'overall':>9}{'vibecoder':>11}{'paraphrase':>12}")
for mth, (ov, fl) in pool_stats.items():
    print(f"{mth:<16}{ov[150]/ov['n']:>9.2f}{fl['vibecoder'][150]/fl['vibecoder']['n']:>11.2f}"
          f"{fl['paraphrase'][150]/fl['paraphrase']['n']:>12.2f}")

print(f"\nThe decision: if 'keyword (only)' recall@{PREFILTER_K} stays ~1.0 at this size, no embedder")
print("is needed — FTS alone fills the pool. If it DROPS and +gemma restores it more than +MiniLM,")
print("that gap (esp. on vibecoder/paraphrase) is exactly what gemma buys you at scale.")
