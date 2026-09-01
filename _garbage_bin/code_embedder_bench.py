"""
CODE embedder bake-off for Aeve's find_symbol: jina  vs  gte-modernbert-base.

HARD cases only: a function whose docstring describes it in words that do NOT appear in its
name, so lexical search cannot reach it — the docstring's first line becomes the "stupid prompt"
and only meaning finds the target. Corpus = a folder of .py you pass, else installed pip packages.

Methods:
  * keyword  — name/signature word overlap (lexical floor)
  * jina     — jinaai/jina-embeddings-v2-base-code  (current; Apache-2.0; needs trust_remote_code)
  * gte-mb   — Alibaba-NLP/gte-modernbert-base       (Apache-2.0; 149M; 8192 ctx; NO prefix; NO
               trust_remote_code — no third-party code runs at load, which enterprises like)

Both are Apache-2.0 and ungated, so this is a pure recall-vs-latency call, not a license one.
Reports recall@1/5/10 + MRR + per-query latency + one-time build time.

    python code_embedder_bench.py [folder]      # e.g. a client repo, or D:\\Aeve\\thinking

gte-modernbert needs transformers>=4.48 (ModernBERT arch). It self-skips with a note otherwise:
    pip install -U sentence-transformers transformers
"""
import sys, os, re, ast, glob, time, random
import numpy as np
from sentence_transformers import SentenceTransformer

#   label,   hf name,                                trust_remote_code
MODELS = [
    ("jina",   "jinaai/jina-embeddings-v2-base-code", True),
    ("gte-mb", "Alibaba-NLP/gte-modernbert-base",     False),
]
N_CASES = 120

STOP = set(("the a an of to and for this that with from into given return returns value object will "
    "when used use using based if its it on in is are as or by be not any all can may via each such "
    "then than out up we you your our their his her which what where whether must should would could "
    "also only just so no do does done get set new self cls none true false").split())

_EXCL = ("/.venv/", "/venv/", "/site-packages/", "/__pycache__/", "/.git/",
         "/node_modules/", "/.aeve/", ".dist-info/", "/build/", "/dist/")
def files(arg):
    # ALWAYS skip envs/vendored/build dirs (even for an explicit folder) so we bench YOUR code,
    # not the thousands of functions in .venv — that's what made D:\\Aeve scan 9,558 symbols.
    root = arg or "."
    out = []
    for p in glob.glob(os.path.join(root, "**", "*.py"), recursive=True):
        pl = p.replace("\\", "/").lower()
        if not any(x in pl for x in _EXCL):
            out.append(p)
    return out

symbols, cases = [], []
for path in files(sys.argv[1] if len(sys.argv) > 1 else None):
    try:
        src = open(path, encoding="utf-8", errors="ignore").read(); tree = ast.parse(src)
    except Exception:
        continue
    for p in ast.walk(tree):
        for c in ast.iter_child_nodes(p):
            c._parent = p
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        par = getattr(node, "_parent", None)
        cls = par.name if isinstance(par, ast.ClassDef) else ""
        qname = f"{cls}.{node.name}" if cls else node.name
        seg = ast.get_source_segment(src, node) or node.name
        symbols.append((qname, (qname + " " + node.name).lower(), f"{qname}\n{seg[:800]}"))
        doc = ast.get_docstring(node)
        if not doc:
            continue
        first = doc.strip().split("\n")[0].split(". ")[0]
        words = [w for w in re.findall(r"[a-z][a-z]{3,}", first.lower()) if w not in STOP]
        if len(words) < 2:
            continue
        nm = node.name.lower().strip("_")
        if any(w in nm or nm in w for w in words):     # HARD only: name shares no doc word
            continue
        cases.append((" ".join(words[:8]), qname))

# de-dup symbols by qname
d = {}
for q, nm, txt in symbols:
    d.setdefault(q, (q, nm, txt))
symbols = list(d.values())
random.seed(7); random.shuffle(cases); cases = cases[:N_CASES]
qn = [s[0] for s in symbols]; texts = [s[2] for s in symbols]
print(f"[bench v3 | venv-excluded | modernbert-safe]  symbols indexed: {len(symbols)} | HARD cases: {len(cases)}")
if not cases:
    print("No hard cases in this corpus. Pass a folder of documented .py, e.g.:")
    print("   python code_embedder_bench.py D:\\Aeve       (or a client repo / a library folder)")
    sys.exit(0)

def words_of(s): return set(re.findall(r"[a-z]{3,}", s.lower()))
namew = [words_of(s[1]) for s in symbols]
def kw_rank(q):
    qw = words_of(q)
    return sorted(range(len(symbols)), key=lambda i: -len(qw & namew[i]))

KS = (1, 5, 10)
def blank(): return {**{k: 0 for k in KS}, "mrr": 0.0, "n": 0}
def add(a, pos):
    a["n"] += 1; a["mrr"] += 1.0 / (pos + 1)
    for k in KS:
        if pos < k: a[k] += 1
def pos_of(order, tgt):
    for r, i in enumerate(order):
        if qn[i] == tgt: return r
    return len(order)

results, qms, builds = {}, {}, {}
kv = blank()
for q, tgt in cases:
    add(kv, pos_of(kw_rank(q), tgt))
results["keyword"] = kv; qms["keyword"] = 0.0; builds["keyword"] = 0.0

for label, name, trust in MODELS:
    print(f"loading + embedding {label} ({name}) ...")
    is_mbert = "modernbert" in name.lower()
    try:
        skw = {}
        if is_mbert:
            # ModernBERT defaults to torch.compile (reference_compile) + a fused-attention path
            # that HANGS / is unusably slow on CPU + Windows (first batch never returns). Kill
            # both, several ways, so an old sentence-transformers can't ignore the kwargs.
            skw = dict(model_kwargs={"attn_implementation": "eager"},
                       config_kwargs={"reference_compile": False})
        m = SentenceTransformer(name, trust_remote_code=trust, **skw)
        if is_mbert:
            try: m[0].auto_model.config.reference_compile = False
            except Exception: pass
            try: m.max_seq_length = 512          # symbols are short; 8192 ctx just wastes CPU
            except Exception: pass
        t = time.perf_counter()
        D = m.encode(texts, normalize_embeddings=True, batch_size=(16 if is_mbert else 32),
                     show_progress_bar=len(texts) > 50)
        builds[label] = time.perf_counter() - t
    except Exception as e:
        print(f"  SKIP {label}: {type(e).__name__}: {str(e)[:140]}")
        if "gte" in label:
            print("  (gte-modernbert needs transformers>=4.48: pip install -U transformers)")
        continue
    a = blank(); tms = 0.0
    for q, tgt in cases:
        t = time.perf_counter()
        qv = m.encode([q], normalize_embeddings=True)[0]
        order = list(np.argsort(-(D @ qv)))
        tms += (time.perf_counter() - t) * 1000
        add(a, pos_of(order, tgt))
    results[label] = a; qms[label] = tms / len(cases)

order_out = ["keyword"] + [l for l, _, _ in MODELS if l in results]
print(f"\n{'method':<10}{'R@1':>7}{'R@5':>7}{'R@10':>7}{'MRR':>8}{'q_ms':>8}{'build_s':>9}")
for mth in order_out:
    a = results[mth]; N = a["n"]
    print(f"{mth:<10}{a[1]/N:>7.2f}{a[5]/N:>7.2f}{a[10]/N:>7.2f}{a['mrr']/N:>8.3f}"
          f"{qms[mth]:>8.1f}{builds[mth]:>9.1f}")
print("\nBoth Apache-2.0 + ungated, so decide on recall vs q_ms. If gte-mb wins recall at ~equal")
print("latency, it's a clean swap (longer context, no trust_remote_code). If jina holds, keep it.")
