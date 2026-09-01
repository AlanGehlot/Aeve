"""
A ranked repo overview from the graph store — Aeve's own take on aider's repo map.

Cold-start problem: before find_symbol knows WHAT to search for, the model benefits from a cheap,
compact "what matters in this repo" overview. This ranks symbols by how much the rest of the
codebase depends on them (IMPORTS + INHERITS edges), runs PageRank so widely-used definitions
float up, and renders the top of that ranking within a token budget — grouped by file, signatures
only. Built over Aeve's existing graph, so there is NO external dependency (no aider, no networkx).

Optionally personalize the ranking toward a set of `focus_paths` (the files in play right now),
exactly like aider seeds its PageRank with the chat files — so the map tilts toward their
neighbourhood instead of pure global importance.

    python -m aeve_graph.repomap <root> [max_tokens]
"""
import os
import hashlib
from collections import defaultdict

from memory.logger import get_logger

logger = get_logger(__name__)


def _pagerank(node_ids, edges, focus_ids=None, damping=0.85, iters=30):
    """Standard PageRank over a directed graph. An edge (src -> dst) means src IMPORTS/INHERITS
    dst, so rank flows toward the depended-upon symbol. `focus_ids` biases the teleport vector
    (personalized PageRank); None = uniform. Returns {node_id: score}."""
    nodes = list(node_ids)
    nset = set(nodes)
    n = len(nodes)
    if not n:
        return {}
    out = defaultdict(list)
    for s, t in edges:
        if s in nset and t in nset and s != t:
            out[s].append(t)
    if focus_ids:
        f = {i for i in focus_ids if i in nset} or nset
        base = {i: (1.0 / len(f) if i in f else 0.0) for i in nodes}
    else:
        base = {i: 1.0 / n for i in nodes}
    rank = {i: 1.0 / n for i in nodes}
    for _ in range(iters):
        nxt = {i: (1.0 - damping) * base[i] for i in nodes}
        dangling = 0.0
        for i in nodes:
            outs = out.get(i)
            if not outs:
                dangling += rank[i]
                continue
            share = damping * rank[i] / len(outs)
            for t in outs:
                nxt[t] += share
        if dangling:                      # redistribute sinks along the teleport vector
            spill = damping * dangling
            for i in nodes:
                nxt[i] += spill * base[i]
        rank = nxt
    return rank


def build_map(store, root, max_tokens=1000, focus_paths=None):
    """Render the ranked overview string from an open GraphStore. Empty string on an empty graph."""
    rows = store.db.execute(
        "SELECT id, path, qname, kind, signature FROM nodes").fetchall()
    if not rows:
        return ""
    edges = store.db.execute(
        "SELECT src_id, dst_id FROM edges WHERE kind IN ('IMPORTS','INHERITS')").fetchall()

    focus_ids = None
    if focus_paths:
        want = {os.path.normpath(os.path.abspath(p)) for p in focus_paths}
        focus_ids = [r[0] for r in rows if os.path.normpath(r[1]) in want] or None

    rank = _pagerank([r[0] for r in rows], edges, focus_ids)
    ranked = sorted(rows, key=lambda r: -rank.get(r[0], 0.0))

    def toks(s):
        return max(1, len(s) // 4)

    byfile, order, budget = {}, [], 0
    for _id, path, qname, kind, sig in ranked:
        entry = (sig or qname or "").strip().replace("\n", " ")
        if not entry:
            continue
        rel = os.path.relpath(path, root).replace("\\", "/")
        new_file = rel not in byfile
        cost = toks(entry) + 1 + (toks(rel) + 1 if new_file else 0)
        if budget + cost > max_tokens:
            break
        if new_file:
            order.append(rel)
            byfile[rel] = []
        byfile[rel].append(entry)
        budget += cost

    out = []
    for rel in order:
        out.append(f"{rel}:")
        for e in byfile[rel][:50]:
            out.append(f"  {e}")
    return "\n".join(out)


def repo_map_for(root, max_tokens=1000, focus_paths=None):
    """Build/refresh the graph for `root` (respecting .gitignore via index.walk) and return the
    ranked overview. Safe to call anywhere; returns '' if the graph can't be built."""
    try:
        import bootstrap
        from aeve_graph.index import build, format_health
        root = os.path.abspath(root)
        key = hashlib.sha256(root.encode()).hexdigest()[:12]
        store, _r, stats = build(root, str(bootstrap.get_app_dir() / f"graph_{key}.db"))
        try:
            # Not folded into the returned map: this string goes straight into a model
            # prompt under a token budget, and "34 languages have no edges" is operator
            # news, not context. Logging it is still the difference between a diagnostic
            # and a value that was computed and dropped on the floor one line later.
            report = format_health(stats)
            if report:
                logger.warning("repo graph incomplete for %s:\n%s", root, report)
            return build_map(store, root, max_tokens, focus_paths)
        finally:
            # This function is called once per orchestrator per run and used to build a
            # fresh GraphStore and drop it unreferenced. Every one of those left an open
            # sqlite handle on graph_<key>.db: WAL cannot checkpoint while a reader is
            # live, so the -wal file grew all run, and on Windows the open handle blocks
            # replacing the db at all.
            store.close()
    except Exception:
        return ""


if __name__ == "__main__":
    import sys
    target = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
    budget = int(sys.argv[2]) if len(sys.argv) > 2 else 1000
    print(repo_map_for(target, budget) or "(empty — no graph / no symbols)")
