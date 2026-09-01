"""
Semantic code search with jina-embeddings-v2-base-code.

Runs anywhere with internet (your machine) — it downloads the model from HuggingFace,
which the Cowork cloud sandbox blocks. Standalone: uses Python's `ast`, no Aeve imports.

SETUP (once):
    pip install sentence-transformers einops

RUN:
    # test the built-in probes on a folder of .py files
    python semantic_search.py D:\\Aeve\\testproj
    # or ad-hoc: search a folder with your own query
    python semantic_search.py D:\\Aeve "verify a request signature"

Point it at real code (e.g. D:\\Aeve\\thinking) and edit PROBES to sanity-check whether
concept queries rank the right functions #1. That's your CodeSearchNet-style eval; swap
the model string for nomic-embed-code / SFR-Embedding-Code to compare.
"""
import sys, os, ast, glob, numpy as np
from sentence_transformers import SentenceTransformer

MODEL = "jinaai/jina-embeddings-v2-base-code"

# concept query -> the qualified name you expect to win (edit for your codebase)
PROBES = [
    ("make sure the saved bytes have not been tampered with", "KVStore._checksum"),
    ("compute the value used to detect data corruption",       "KVStore._checksum"),
    ("keep the user's session so it survives a reload",        "Session.save"),
    ("bring back a previously stored session",                 "Session.restore"),
    ("convert an object into a storable byte form",            "KVStore._encode"),
]

def symbols(folder):
    out = []  # (qualified_name, text_to_embed)
    for path in glob.glob(os.path.join(folder, "**", "*.py"), recursive=True):
        try:
            src = open(path, encoding="utf-8", errors="ignore").read()
            tree = ast.parse(src)
        except Exception:
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                cls = getattr(node, "_cls", "")
                qn = f"{cls}.{node.name}" if cls else node.name
                seg = ast.get_source_segment(src, node) or node.name
                out.append((qn, f"{qn}\n{seg[:1500]}"))
                if isinstance(node, ast.ClassDef):
                    for c in node.body:
                        if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            seg2 = ast.get_source_segment(src, c) or c.name
                            out.append((f"{node.name}.{c.name}", f"{node.name}.{c.name}\n{seg2[:1500]}"))
    # dedup by qualified name
    seen = {}
    for qn, t in out:
        seen.setdefault(qn, t)
    return list(seen.items())

def main():
    folder = sys.argv[1] if len(sys.argv) > 1 else "."
    query = sys.argv[2] if len(sys.argv) > 2 else None
    syms = symbols(folder)
    print(f"indexing {len(syms)} symbols from {folder} with {MODEL} ...")
    model = SentenceTransformer(MODEL, trust_remote_code=True)
    S = model.encode([t for _, t in syms], normalize_embeddings=True, show_progress_bar=False)

    def rank(q):
        qv = model.encode([q], normalize_embeddings=True)[0]
        order = np.argsort(-(S @ qv))
        return [syms[i][0] for i in order]

    if query:
        print(f"\nQ: {query!r}")
        for name in rank(query)[:8]:
            print("   ", name)
        return

    t1 = t3 = 0
    for q, target in PROBES:
        ranked = rank(q)
        r = ranked.index(target) + 1 if target in ranked else 99
        t1 += (r == 1); t3 += (r <= 3)
        print(f"Q: {q!r}\n   top3={ranked[:3]}  target={target} rank={r}")
    print(f"\nSEMANTIC (jina): top-1 {t1}/{len(PROBES)}  top-3 {t3}/{len(PROBES)}")

if __name__ == "__main__":
    main()
