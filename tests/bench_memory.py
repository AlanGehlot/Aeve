"""
Stage-1 recall: does indexing raw_content actually help?

There is no aider counterpart for this component - aider keeps chat history and
a repo map but has no cross-session retrieval - so this is a before/after
against the previous schema, not a head-to-head.

Corpus is built to mirror what Aeve really stores: one entry per completed task,
with a terse summary in core.py's exact format and the code as raw_content.

    summary     "Task: <task> | Decision: <decision>"
    tags        the record_interaction heuristic (>4 chars, minus stopwords, 10 max)
    raw_content the actual function source

Queries are drawn from identifiers that appear ONLY inside the code, never in
the summary or tags - "how did we handle exponential backoff" when the summary
just says "Task: fix retries". That is the realistic recall case and the one the
old schema could not serve at all.

No models required.
"""
import os, re, sys, glob, random, sqlite3, tempfile, statistics
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

STOPWORDS = {"would", "could", "using", "that", "this", "with", "from", "have",
             "been", "which", "about", "their", "there", "these", "those",
             "should", "where", "because", "please", "refactor", "update",
             "create", "change", "delete", "remove"}


def make_tags(task):
    words = re.findall(r"\b[a-zA-Z_]+\b", task)
    tags = [w.lower() for w in words if len(w) > 4 and w.lower() not in STOPWORDS]
    return list(dict.fromkeys(tags))[:10]


OLD_SCHEMA = """
CREATE TABLE entries (id INTEGER PRIMARY KEY AUTOINCREMENT, summary TEXT,
                      tags TEXT, raw_content TEXT, embeddings TEXT);
CREATE VIRTUAL TABLE entries_fts USING fts5(summary, tags,
                      content='entries', content_rowid='id');
CREATE TRIGGER entries_ai AFTER INSERT ON entries BEGIN
  INSERT INTO entries_fts(rowid, summary, tags) VALUES (new.id, new.summary, new.tags);
END;"""

NEW_SCHEMA = """
CREATE TABLE entries (id INTEGER PRIMARY KEY AUTOINCREMENT, summary TEXT,
                      tags TEXT, raw_content TEXT, embeddings TEXT);
CREATE VIRTUAL TABLE entries_fts USING fts5(summary, tags, raw_content,
                      content='entries', content_rowid='id');
CREATE TRIGGER entries_ai AFTER INSERT ON entries BEGIN
  INSERT INTO entries_fts(rowid, summary, tags, raw_content)
  VALUES (new.id, new.summary, new.tags, new.raw_content);
END;"""


def build(schema, rows):
    path = tempfile.mktemp(suffix=".db")
    c = sqlite3.connect(path)
    c.executescript(schema)
    for summary, tags, raw in rows:
        c.execute("INSERT INTO entries (summary,tags,raw_content) VALUES (?,?,?)",
                  (summary, tags, raw))
    c.commit()
    return c


def search(conn, query, top_k=5):
    tokens = [t for t in re.findall(r"\w+", query) if len(t) > 2]
    if not tokens:
        return []
    q = " OR ".join(f'"{t}"' for t in tokens)
    try:
        return [r[0] for r in conn.execute(
            "SELECT rowid FROM entries_fts WHERE entries_fts MATCH ? "
            "ORDER BY bm25(entries_fts) LIMIT ?", (q, top_k))]
    except sqlite3.OperationalError:
        return []


def harvest(paths, want):
    """(function_name, source) pairs from real code."""
    out = []
    for p in paths:
        try:
            src = open(p, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        for m in re.finditer(r"^def ([a-z_][a-z0-9_]*)\(", src, re.M):
            name = m.group(1)
            body = src[m.start():m.start() + 1200]
            if len(body.split("\n")) > 6:
                out.append((name, body))
            if len(out) >= want:
                return out
    return out


def main():
    files = (glob.glob("/tmp/bench/bench_repos/flask/src/flask/**/*.py", recursive=True) +
             glob.glob("/tmp/find/target/**/*.py", recursive=True)[:400])
    funcs = harvest(files, 300)
    random.seed(4)
    random.shuffle(funcs)
    funcs = funcs[:200]

    rows, probes = [], []
    for name, body in funcs:
        task = f"fix the {name.replace('_', ' ')} behaviour"
        summary = f"Task: {task} | Decision: adjusted the implementation"
        tags = ",".join(make_tags(task))
        rows.append((summary, tags, body))
        # a distinctive identifier that lives ONLY in the body
        ids = [w for w in re.findall(r"\b[a-z_][a-z0-9_]{7,}\b", body)
               if w not in summary and w not in tags and w != name]
        if ids:
            probes.append((len(rows), max(set(ids), key=ids.count)))

    old, new = build(OLD_SCHEMA, rows), build(NEW_SCHEMA, rows)
    print(f"corpus: {len(rows)} memory entries   probes: {len(probes)}")
    print("query = an identifier that appears only inside the stored code\n")

    res = {}
    for label, conn in (("old (summary+tags)", old), ("new (+raw_content)", new)):
        hit = mrr = 0
        for row_id, token in probes:
            got = search(conn, token, top_k=5)
            if row_id in got:
                hit += 1
                mrr += 1.0 / (got.index(row_id) + 1)
        res[label] = (hit / len(probes), mrr / len(probes))
        print(f"  {label:<22} recall@5 {hit/len(probes):>6.1%}   MRR {mrr/len(probes):>5.3f}")

    a, b = res["old (summary+tags)"][0], res["new (+raw_content)"][0]
    print(f"\n  recall@5: {a:.1%} -> {b:.1%}")

    # and the case the old schema COULD serve, to check nothing regressed
    print("\nsanity: queries drawn from the summary line (old schema's home turf)")
    for label, conn in (("old (summary+tags)", old), ("new (+raw_content)", new)):
        hit = 0
        for i, (name, _) in enumerate(funcs, start=1):
            got = search(conn, name.replace("_", " "), top_k=5)
            hit += i in got
        print(f"  {label:<22} recall@5 {hit/len(funcs):>6.1%}")


if __name__ == "__main__":
    main()
