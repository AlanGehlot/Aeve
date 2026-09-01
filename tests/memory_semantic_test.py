"""
Which retriever is best for Aeve's MEMORY (English prose) with vibe-coder prompts?

Bake-off over 15 session-derived memories + 12 casual/low-overlap prompts. Each model gets
its CORRECT asymmetric prompting (a rigged encode makes a good model look bad):
  * keyword     — word-overlap ranking (what FTS5 roughly does on zero-overlap queries)
  * MiniLM      — all-MiniLM-L6-v2 (general; symmetric; what memory ships today)
  * arctic-xs   — snowflake-arctic-embed-xs (retrieval-tuned, 22M/384d, Apache-2.0)
  * arctic-m    — snowflake-arctic-embed-m  (retrieval-tuned, 110M/768d, Apache-2.0)
  * gemma-300m  — google/embeddinggemma-300m (300M/768d MRL, Gemma license, GATED) [optional]

To enable EmbeddingGemma: accept its license on its HF page, `huggingface-cli login`, then
uncomment its line in MODELS below. It's left off by default so the normal run needs no token.

    python memory_semantic_test.py

Live-system reminder: none of this runs below memory_full_scan_max (800) — there the LLM
selector reads every summary and out-matches all of these. This tunes the large-corpus
FTS5 prefilter only.
"""
import re, time, numpy as np
from sentence_transformers import SentenceTransformer

# per-model prompt formatters (query side, document side). A rigged encode understates a model.
def plain(x):    return x
def arctic_q(x): return "Represent this sentence for searching relevant passages: " + x
def gemma_q(x):  return "task: search result | query: " + x
def gemma_d(x):  return "title: none | text: " + x

#   label,        hf name,                                 query_fmt,  doc_fmt
MODELS = [
    ("MiniLM",     "all-MiniLM-L6-v2",                      plain,      plain),
    ("arctic-xs",  "Snowflake/snowflake-arctic-embed-xs",   arctic_q,   plain),
    ("arctic-m",   "Snowflake/snowflake-arctic-embed-m",    arctic_q,   plain),
    ("gemma-300m", "google/embeddinggemma-300m",            gemma_q,    gemma_d),  # gated: accept license + hf login
]

MEMORIES = [
 "Alan is building Aeve, a two-phase ReAct coding agent, and wants to sell it to cover about 19k euro of tuition due September 2027.",
 "Decision: bootstrap Aeve and build it to sell; do not raise VC funding, because funding blocks a small exit.",
 "Go-to-market is B2B through Alan's father, a senior regional sales manager at CMS IT Services in Gurugram; positioning is on-prem and privacy-first, client code never leaves the building.",
 "Fixed the context bundler: it truncated a function's dependencies alphabetically at a cap of 10 and dropped the methods the function actually calls. Switched to depth-first ranking and raised the cap to 25; hard-case recall went from 57 percent to 96 percent.",
 "Added a requests-per-minute throttle in thinking/ratelimit.py with a clock control next to the send button, so free-tier runs stop dying on 429 errors.",
 "Added a per-run wall-clock profiler that writes logs/perf files so we can see whether time went to model generation, throttle waiting, or tools.",
 "The run that burned 500k tokens was on the openrouter free model, which has no prompt caching, so all 27 calls re-sent the whole growing context. The fix is a paid Gemini tier.",
 "budget.py priced Gemini Flash at the wrong blended rate; corrected it to 1.50 dollars input and 7.50 dollars output per million tokens.",
 "The chess app moves pieces by clicking a square, not by dragging, which is why the pieces feel snappy instead of smooth.",
 "Benchmarked meaning-based code search with the jina embedder: 86 percent top-5 on hard cases versus 2 percent for keyword and thesaurus.",
 "The Collins dictionary idea failed: the PDF was a scanned image with no text, and an English dictionary does not map a concept like integrity to the identifier checksum.",
 "Semantic lookup takes about 80 milliseconds once the model is loaded and the vectors are cached; only the one-time index build is slow.",
 "The embedder runs fully offline after a one-time download, so it fits the air-gapped enterprise pitch: ship the model file inside the installer.",
 "Added an active-set so a vague instruction like 'edit it' resolves to the file that was just touched, without re-reading the whole project.",
 "HuggingFace downloads are blocked inside the cloud sandbox, so the model tests have to run on Alan's own machine.",
]

PROBES = [
 ("how do i make this cost me less",                     6),
 ("why did it keep dying on the limits",                 4),
 ("how am i even gonna make money off this",             0),
 ("who's gonna actually buy the thing",                  2),
 ("why does the chess feel janky af",                    8),
 ("the search that gets what i mean not the words",      9),
 ("that dictionary thing that flopped",                 10),
 ("why was that one run stupid expensive",               6),
 ("will the smart search work for enterprise no wifi",  12),
 ("how snappy is the meaning search",                   11),
 ("when i say 'fix it' how does it know what",          13),
 ("why cant you just download it yourself",             14),
]

STOP = set("the a an of to and for this that with from into is are be it its on in do how "
           "why when what who make made get got does did was were i you u my me so if".split())
def words(s): return {w for w in re.findall(r"[a-z]{3,}", s.lower()) if w not in STOP}
def kw_rank(q):
    qw = words(q)
    return sorted(range(len(MEMORIES)), key=lambda i: -len(qw & words(MEMORIES[i])))

encoders = {}
load_s, build_s, dim = {}, {}, {}
ok = []                                   # models that actually loaded (gated/absent ones skip)
for label, name, qf, df in MODELS:
    print(f"  loading {label} ({name}) ...")
    try:
        t = time.perf_counter()
        m = SentenceTransformer(name)
        load_s[label] = time.perf_counter() - t                 # one-time model load
        t = time.perf_counter()
        D = m.encode([df(x) for x in MEMORIES], normalize_embeddings=True, show_progress_bar=False)
        build_s[label] = time.perf_counter() - t                # one-time corpus embed = the CACHE
        dim[label] = D.shape[1]
        encoders[label] = (m, D, qf)
        ok.append(label)
    except Exception as e:
        print(f"    SKIP {label}: {type(e).__name__}: {str(e)[:140]}")
        if "gemma" in label:
            print("    (EmbeddingGemma is GATED: accept its license on HF, `huggingface-cli login`,")
            print("     and `pip install -U sentence-transformers transformers`, then re-run.)")

qms = {l: 0.0 for l in ok}
def sem_rank(label, q):
    m, D, qf = encoders[label]
    t = time.perf_counter()
    qv = m.encode([qf(q)], normalize_embeddings=True)[0]        # the ONLY per-lookup work...
    order = np.argsort(-(D @ qv))                               # ...plus this dot product (sub-ms)
    qms[label] += (time.perf_counter() - t) * 1000
    return list(order)

methods = ["keyword"] + ok
score = {mm: [0, 0] for mm in methods}
print(f"\n{'prompt':<44}" + "".join(f"{mm:>11}" for mm in methods) + "   (rank; 1=perfect)")
for q, tgt in PROBES:
    ranks = {"keyword": kw_rank(q)}
    for label in ok:
        ranks[label] = sem_rank(label, q)
    row = f"{q[:42]:<44}"
    for mm in methods:
        p = ranks[mm].index(tgt) + 1
        score[mm][0] += p <= 1
        score[mm][1] += p <= 3
        row += f"{p:>11}"
    print(row)

n = len(PROBES)
print(f"\n{'method':<12}{'recall@1':>10}{'recall@3':>10}{'dim':>6}{'load_s':>9}"
      f"{'build_s':>9}{'q_ms':>8}")
print(f"{'keyword':<12}{score['keyword'][0]}/{n:<8}{score['keyword'][1]}/{n}"
      f"{'-':>6}{'-':>9}{'-':>9}{'~0':>8}")
for label in ok:
    print(f"{label:<12}{score[label][0]}/{n:<8}{score[label][1]}/{n}"
          f"{dim[label]:>6}{load_s[label]:>9.1f}{build_s[label]:>9.2f}{qms[label]/n:>8.1f}")
print("\nload_s + build_s are paid ONCE and cached to disk; q_ms is the only per-lookup cost.")
print("Pick on q_ms + recall. Bigger models buy recall but cost q_ms roughly in proportion to size.")
