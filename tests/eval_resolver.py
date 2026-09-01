"""
Resolver accuracy vs computable ground truth.

Python relative imports have a deterministic answer: `from ..core.base import X`
inside a/b/c.py must resolve to a/core/base.py (or its package __init__).
We compute that independently and compare.
"""
import os, sys, re
sys.path.insert(0, "/tmp/graph")
from aeve_graph.index import build
from aeve_graph.resolve import tokenize, is_relative

root = sys.argv[1]; db = sys.argv[2]
if os.path.exists(db): os.remove(db)
store, rz, st = build(root, db)

def truth_python_relative(importer, module):
    """Ground truth for a python relative import, computed from the filesystem."""
    dots = len(module) - len(module.lstrip("."))
    rest = module[dots:]
    d = os.path.dirname(os.path.abspath(importer))
    for _ in range(dots - 1):
        d = os.path.dirname(d)
    if rest:
        d = os.path.join(d, *rest.split("."))
    for cand in (d + ".py", os.path.join(d, "__init__.py")):
        if os.path.exists(cand):
            return os.path.abspath(cand)
    return None

internal = resolved = correct = exact = 0
wrong = []
for rid, path, lang, kind, module, name, child, line in store.raw_rels("import"):
    if lang != "python" or not is_relative(module):
        continue
    gt = truth_python_relative(path, module)
    if gt is None:
        continue
    internal += 1
    got, conf, why = rz.resolve(module, name, importer=path, lang=lang)
    if got:
        resolved += 1
        if os.path.abspath(got) == gt:
            correct += 1
            if conf >= 1.0: exact += 1
        else:
            wrong.append((os.path.relpath(path, root), module, name,
                          os.path.relpath(got, root), os.path.relpath(gt, root), round(conf,2)))

print(f"repo: {root}")
print(f"nodes {st['nodes']}  files {st['files_parsed']}  parse {st['parse_s']}s  resolve {st['resolve_s']}s\n")
print(f"python relative imports with computable ground truth : {internal}")
print(f"  resolved to something : {resolved:>4}  ({resolved/max(1,internal):.0%})")
print(f"  resolved CORRECTLY    : {correct:>4}  ({correct/max(1,internal):.0%})")
print(f"  of those, confidence 1.0 (graph-verified): {exact}")
if wrong:
    print(f"\n  {len(wrong)} wrong:")
    for w in wrong[:8]: print("   ", w)

# how many imports are external (correctly unresolvable)
ext = tot = 0
for rid, path, lang, kind, module, name, child, line in store.raw_rels("import"):
    tot += 1
    got, conf, why = rz.resolve(module, name, importer=path, lang=lang)
    if got is None: ext += 1
print(f"\nall imports: {tot}   unresolved: {ext} (stdlib/third-party - correct to skip)")
