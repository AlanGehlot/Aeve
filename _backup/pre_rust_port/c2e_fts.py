"""c2e_fts -- BM25 OVER FUNCTIONS. NO MODEL, NO MINUTES.

WHY THE EMBEDDER IS OUT

Ranking 890,000 candidate lines through jina-code was 1-3 minutes per query and
did not clearly beat the token ranker it was meant to replace. int8, AVX2 and
length-sorted batching are constant factors on a linear cost, and the input was
two orders of magnitude too big. `c2e_embed.py` stays on disk -- it works, and
the cross-encoder idea may still be worth a second stage one day -- but nothing
calls it now.

WHAT REPLACES IT, AND WHAT IT IS NOT

SQLite FTS5, which this project already runs one level up: `FileGate` in
`code2english.py` is BM25 over identifier-split FILE text. This is the same
index at FUNCTION granularity, and it inherits that file's hard-won lessons --
delete by rowid not by an unindexed column, index the join key, keep the PATH
as its own signal rather than another copy of a body token.

Be exact about what BM25 buys. It is not a smarter ranker than the token web's
`log(n) x log(lift)`; both are IDF over term overlap. What it adds is LENGTH
NORMALISATION. Without it a 200-line function outranks the correct 3-line one
by having more surface to match against, which is precisely the failure mode of
a ranker built on token counts. That is the whole gain, and it is worth having.

It is lexical, so it CANNOT bridge English to code -- "out by one" will never
match `errindex` by any amount of BM25. The bridge, `land_english` and the
containment hop are untouched and still do that job. This ranks what they
already landed. Feed it raw symptom words and it reproduces the original
17-of-20 "not a candidate" failure; feed it the EXPANDED terms and it reorders
a pool that already contains the answer.

THE UNIT IS THE FUNCTION

A line is too thin to rank -- two hundred `return False` lines are the same
string and tie forever. A function has a name, a signature and a body. Ranking
~400 functions and handing over the lines of the best 40 keeps presence far
more cheaply than picking one line out of 4,400: the target only has to be in
the right FUNCTION, which is a much easier thing to be right about.
"""
from __future__ import annotations

import os
import re
import sqlite3

__all__ = ["FunctionIndex", "spans_of"]

_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_DEF = ("def ", "async def ", "class ")


def _split(name: str):
    """camelCase / snake_case / dotted -> words, plus the whole name.

    The WHOLE name is kept alongside its pieces because they answer different
    questions: `errindex` as one token is rare and picks out a handful of
    functions, while `err` and `index` are common and pick out thousands. Both
    are wanted -- BM25's IDF will weight them apart on its own, which is
    exactly the thing it is good at and the reason not to choose here.
    """
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    s = s.replace("_", " ").replace("-", " ").replace(".", " ")
    out = [p.lower() for p in s.split() if p]
    low = name.lower()
    if low and low not in out:
        out.append(low)
    return out


def spans_of(src_lines):
    """(start, end, qualname) for every def/class in a file, by indentation.

    Deliberately not an AST parse. `c2e_web` reads corpora that do not all
    parse -- that is why its tokeniser is a regex -- and an index that silently
    skips the unparseable files is an index with holes exactly where the messy
    code is. Indentation is enough to bound a body, and a wrong boundary costs
    a few lines of context, not a missing function.
    """
    stack, spans = [], []
    for i, ln in enumerate(src_lines):
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        ind = len(ln) - len(ln.lstrip())
        while stack and ind <= stack[-1][0]:
            _sind, nm, start, parents = stack.pop()
            spans.append((start, i - 1, ".".join(parents + [nm])))
        if s.startswith(_DEF):
            nm = s.split("(")[0].split(":")[0].split()[-1]
            parents = [f[1] for f in stack]
            stack.append((ind, nm, i, parents))
    n = len(src_lines)
    while stack:
        _sind, nm, start, parents = stack.pop()
        spans.append((start, n - 1, ".".join(parents + [nm])))
    return sorted(spans)


class FunctionIndex:
    """FTS5 over functions. Three columns, weighted separately at query time.

    `name`  the function's own name, split. The strongest thing about a
            function is what it is called.
    `body`  every identifier and key-shaped literal inside it, split.
    `path`  the directory and file words. Kept SEPARATE on purpose: a token
            that appears in both the path and the body must not merely score
            twice, it must be able to score DIFFERENTLY. FileGate learned this
            the hard way -- adding path words to the body changed nothing,
            because the target already matched them from its body.
    """

    SCHEMA = 1

    def __init__(self, db_path: str, split=None):
        #: HOW A NAME BECOMES WORDS. Defaults to the local `_split`, which only
        #: knows separators -- and the smoke test showed exactly what that
        #: costs: `errindex` stays one token, so a symptom about an "index"
        #: matches NOTHING. `c2e_web.Web.segment` cuts compounds at morpheme
        #: boundaries the PROJECT itself uses, so pass that in. It is a
        #: constructor argument rather than an import because the index must
        #: not depend on the web, and because the same splitter has to be used
        #: at build AND query time or the two vocabularies never meet.
        self.split = split or _split
        self.path = db_path
        self.db = sqlite3.connect(db_path)
        # A derived cache: if it is lost it rebuilds, so trade durability for
        # write speed. Same pragmas FileGate settled on.
        for p in ("journal_mode=WAL", "synchronous=OFF",
                  "temp_store=MEMORY", "cache_size=-65536"):
            self.db.execute(f"PRAGMA {p}")
        ver = list(self.db.execute("PRAGMA user_version"))[0][0]
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(func)")}
        if cols and ver != self.SCHEMA:
            self.db.executescript("DROP TABLE IF EXISTS func;"
                                  "DROP TABLE IF EXISTS ffts;"
                                  "DROP TABLE IF EXISTS fmeta;")
            self.db.commit()
        self.db.execute("CREATE TABLE IF NOT EXISTS func("
                        "id INTEGER PRIMARY KEY, path TEXT, qual TEXT, "
                        "lo INTEGER, hi INTEGER)")
        # The join key. Without an index on it, every FTS hit scans `func` --
        # the same shape of mistake that made FileGate's first build quadratic.
        self.db.execute("CREATE INDEX IF NOT EXISTS func_path ON func(path)")
        self.db.execute("CREATE TABLE IF NOT EXISTS fmeta("
                        "path TEXT PRIMARY KEY, mtime REAL, size INTEGER)")
        self.db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS ffts USING fts5("
                        "name, body, path, tokenize='unicode61')")
        self.db.execute(f"PRAGMA user_version={self.SCHEMA}")
        self.db.commit()

    # -- build --------------------------------------------------------------
    def sync(self, files, on_progress=None):
        """Index the files whose mtime or size has moved. Incremental."""
        have = {p: (m, s) for p, m, s in
                self.db.execute("SELECT path, mtime, size FROM fmeta")}
        todo = []
        for f in files:
            try:
                st = os.stat(f)
            except OSError:
                continue
            if have.get(f) != (st.st_mtime, st.st_size):
                todo.append((f, st.st_mtime, st.st_size))
        for n, (f, mt, sz) in enumerate(todo, 1):
            self._index_file(f, mt, sz)
            if on_progress and (n % 200 == 0 or n == len(todo)):
                on_progress(n, len(todo))
        self.db.commit()
        return len(todo), len(files)

    def _index_file(self, path, mtime, size):
        # Delete by the indexed key, never by an unindexed column.
        old = [r[0] for r in
               self.db.execute("SELECT id FROM func WHERE path=?", (path,))]
        for i in old:
            self.db.execute("DELETE FROM ffts WHERE rowid=?", (i,))
        self.db.execute("DELETE FROM func WHERE path=?", (path,))
        try:
            src = open(path, encoding="utf-8", errors="replace").read()
        except OSError:
            return
        lines = src.splitlines()
        rel = path.replace("\\", "/")
        pw = []
        for seg in (rel[:-3] if rel.endswith(".py") else rel).split("/"):
            pw += self.split(seg)
        pathtxt = " ".join(dict.fromkeys(pw))
        for lo, hi, qual in spans_of(lines):
            words = []
            for ln in lines[lo:hi + 1]:
                for m in _WORD.finditer(ln):
                    words += self.split(m.group())
            cur = self.db.execute(
                "INSERT INTO func(path, qual, lo, hi) VALUES(?,?,?,?)",
                (path, qual, lo, hi))
            rid = cur.lastrowid
            self.db.execute(
                "INSERT INTO ffts(rowid, name, body, path) VALUES(?,?,?,?)",
                (rid, " ".join(self.split(qual.split(".")[-1])),
                 " ".join(words[:4000]), pathtxt))
        self.db.execute(
            "INSERT OR REPLACE INTO fmeta(path, mtime, size) VALUES(?,?,?)",
            (path, mtime, size))

    # -- query --------------------------------------------------------------
    def rank(self, terms, only=None, limit=200,
             w_name=8.0, w_body=1.0, w_path=3.0):
        """BM25 over the expanded terms. Returns [(score, path, qual, lo, hi)].

        `terms` MUST be the expanded set -- what `land_english` produced, plus
        the bridge -- not the user's raw sentence. FTS5 is lexical: give it
        "out by one" and it matches nothing, which is the failure this whole
        pipeline was built to get past.

        Weights: the name matters most (it is what the function IS), the path
        next (it is what the file is ABOUT), the body least (it is the largest
        and the noisiest). These are defaults, not findings -- sweep them.
        """
        toks = []
        for t in terms:
            #  The SAME splitter as the build side. A term that was indexed as
            #  `err index` and queried as `errindex` matches nothing at all.
            for piece in self.split(re.sub(r"[^A-Za-z0-9_]", "", str(t))):
                if len(piece) > 1:
                    toks.append(f'"{piece}"')
        if not toks:
            return []
        q = " OR ".join(dict.fromkeys(toks))
        # NEGATIVE weights: SQLite's bm25() returns a value that is more
        # negative for a BETTER match, so ordering ASC is ordering by quality.
        sql = ("SELECT bm25(ffts, ?, ?, ?) AS s, f.path, f.qual, f.lo, f.hi "
               "FROM ffts JOIN func f ON f.id = ffts.rowid "
               "WHERE ffts MATCH ? ORDER BY s LIMIT ?")
        rows = []
        for s, path, qual, lo, hi in self.db.execute(
                sql, (w_name, w_body, w_path, q, limit * 4)):
            if only is not None and path not in only:
                continue
            rows.append((-s, path, qual, lo, hi))
            if len(rows) >= limit:
                break
        return rows

    def close(self):
        self.db.close()
