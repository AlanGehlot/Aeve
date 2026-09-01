"""SQLite store for the repo graph. Nodes + typed edges, incremental by file hash."""
import sqlite3, os, time

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    path TEXT PRIMARY KEY, lang TEXT, hash TEXT, nlines INTEGER,
    mtime REAL, size INTEGER);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS nodes (
    id INTEGER PRIMARY KEY, path TEXT, lang TEXT, kind TEXT,
    name TEXT, qname TEXT, start_line INTEGER, end_line INTEGER,
    batch_start INTEGER, batch_end INTEGER, signature TEXT, doc TEXT,
    parent_id INTEGER);
CREATE INDEX IF NOT EXISTS ix_nodes_name  ON nodes(name);
CREATE INDEX IF NOT EXISTS ix_nodes_qname ON nodes(qname);
CREATE INDEX IF NOT EXISTS ix_nodes_path  ON nodes(path);

-- unresolved relations, captured at parse time
CREATE TABLE IF NOT EXISTS raw_rel (
    id INTEGER PRIMARY KEY, path TEXT, lang TEXT, kind TEXT,
    module TEXT, name TEXT, child TEXT, line INTEGER);
CREATE INDEX IF NOT EXISTS ix_raw_path ON raw_rel(path);

-- resolved graph edges
CREATE TABLE IF NOT EXISTS edges (
    src_id INTEGER, dst_id INTEGER, kind TEXT, weight REAL, evidence TEXT);
CREATE INDEX IF NOT EXISTS ix_edges_src ON edges(src_id, kind);
CREATE INDEX IF NOT EXISTS ix_edges_dst ON edges(dst_id, kind);

-- Files we could NOT index, and the hash of the exact bytes that failed.
-- A file that fails to parse gets no `files` row, so the stat/hash fast path
-- above can never recognise it: every build re-read it, re-parsed it, failed
-- identically, and moved on with a bare `continue` — forever, with nothing
-- anywhere saying the file is missing from the graph. Keyed by hash so a FIXED
-- file (different bytes) is retried immediately while an untouched broken one
-- is skipped, and so `health()` can report what the graph does not contain.
CREATE TABLE IF NOT EXISTS file_failures (
    path TEXT PRIMARY KEY, hash TEXT, reason TEXT, detail TEXT,
    lang TEXT, first_seen REAL, last_seen REAL);

-- Languages whose query files are incomplete: no tags query (indexed with ZERO
-- symbols) or no relations query (symbols but ZERO edges). Persisted rather
-- than kept in memory because the in-process sets are only populated by an
-- actual parse — an incremental build that parses nothing would otherwise
-- report a perfectly healthy graph for a repo that has 30 edge-less languages.
CREATE TABLE IF NOT EXISTS lang_gaps (
    lang TEXT PRIMARY KEY, missing TEXT, noted REAL);

CREATE VIRTUAL TABLE IF NOT EXISTS node_fts USING fts5(
    qname, signature, doc, path, content='');
"""


class GraphStore:
    def __init__(self, db_path):
        # check_same_thread=False: the index is built and queried from the
        # asyncio thread pool, so the connection outlives the thread that made
        # it. Writes are serialised by the single indexer, reads are concurrent.
        #
        # timeout + WAL: the startup prebuild and the per-task build touch the
        # SAME graph_<key>.db from different threads. Without this a second
        # writer failed instantly with "database is locked", which _graph()
        # surfaces as "Symbol graph unavailable" — silently taking the whole
        # symbol layer (repo-map, find_symbol, the auto code retrieval) offline.
        # WAL lets a reader and a writer coexist; the 30s busy timeout makes a
        # second writer WAIT for the lock instead of erroring on contact.
        self.db = sqlite3.connect(db_path, check_same_thread=False, timeout=30)
        try:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.OperationalError:
            pass
        self.db.executescript(SCHEMA)
        self.db.commit()

    def file_stat(self, path):
        """(hash, mtime, size) or None. Used to skip work before parsing."""
        return self.db.execute(
            "SELECT hash, mtime, size FROM files WHERE path=?", (path,)).fetchone()

    def file_hash(self, path):
        r = self.db.execute("SELECT hash FROM files WHERE path=?", (path,)).fetchone()
        return r[0] if r else None

    def known_paths(self):
        return {r[0] for r in self.db.execute("SELECT path FROM files")}

    def get_meta(self, key):
        r = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r[0] if r else None

    def set_meta(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, str(value)))

    def drop_edges_for(self, paths):
        for p in paths:
            self.db.execute(
                "DELETE FROM edges WHERE src_id IN (SELECT id FROM nodes WHERE path=?) "
                "AND kind IN ('IMPORTS','INHERITS')", (p,))

    def importers_of(self, paths):
        """Distinct source paths of IMPORTS/INHERITS edges pointing INTO `paths`.

        Used before an incremental re-parse: drop_file() deletes a changed
        file's inbound edges (its nodes get new ids), and those edges live in
        OTHER files' raw_rels. Re-resolving just the changed file would never
        recreate them, so the changed file's in-degree would decay on every
        edit. We collect its importers here and add them to the resolve scope.
        """
        if not paths:
            return set()
        out = set()
        for p in paths:
            rows = self.db.execute(
                "SELECT DISTINCT s.path FROM edges e "
                "JOIN nodes s ON s.id = e.src_id "
                "JOIN nodes d ON d.id = e.dst_id "
                "WHERE d.path=? AND e.kind IN ('IMPORTS','INHERITS')", (p,)).fetchall()
            out.update(r[0] for r in rows)
        return out

    def drop_file(self, path):
        self.db.execute("DELETE FROM edges WHERE src_id IN (SELECT id FROM nodes WHERE path=?)", (path,))
        self.db.execute("DELETE FROM edges WHERE dst_id IN (SELECT id FROM nodes WHERE path=?)", (path,))
        # Contentless FTS5 needs its special ``delete`` command with the old
        # column values.  ``delete-all`` followed by a complete rebuild was
        # correct but made a multi-file incremental refresh O(files * nodes).
        self.db.execute(
            "INSERT INTO node_fts(node_fts,rowid,qname,signature,doc,path) "
            "SELECT 'delete',id,qname,COALESCE(signature,''),COALESCE(doc,''),path "
            "FROM nodes WHERE path=?", (path,))
        self.db.execute("DELETE FROM nodes   WHERE path=?", (path,))
        self.db.execute("DELETE FROM raw_rel WHERE path=?", (path,))
        self.db.execute("DELETE FROM files   WHERE path=?", (path,))
        # A path is dropped either because it was deleted or because it is being
        # re-indexed right now; in both cases a stale "this file failed to parse"
        # row would keep reporting a broken file that no longer exists or has
        # just been indexed successfully.
        self.db.execute("DELETE FROM file_failures WHERE path=?", (path,))

    def add_file(self, path, lang, h, nlines, mtime=0.0, size=0):
        self.db.execute("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?)",
                        (path, lang, h, nlines, mtime, size))

    def add_node(self, **kw):
        cur = self.db.execute(
            """INSERT INTO nodes (path,lang,kind,name,qname,start_line,end_line,
               batch_start,batch_end,signature,doc,parent_id)
               VALUES (:path,:lang,:kind,:name,:qname,:start_line,:end_line,
               :batch_start,:batch_end,:signature,:doc,:parent_id)""", kw)
        nid = cur.lastrowid
        self.db.execute("INSERT INTO node_fts (rowid,qname,signature,doc,path) VALUES (?,?,?,?,?)",
                        (nid, kw["qname"], kw["signature"] or "", kw["doc"] or "", kw["path"]))
        return nid

    def add_raw(self, path, lang, kind, module=None, name=None, child=None, line=0):
        self.db.execute(
            "INSERT INTO raw_rel (path,lang,kind,module,name,child,line) VALUES (?,?,?,?,?,?,?)",
            (path, lang, kind, module, name, child, line))

    def add_edge(self, src, dst, kind, weight=1.0, evidence=""):
        self.db.execute("INSERT INTO edges VALUES (?,?,?,?,?)", (src, dst, kind, weight, evidence))

    def commit(self): self.db.commit()

    # ---- health: what the graph could NOT do ----

    def file_failure(self, path):
        """(hash, reason, detail) for a path that previously failed to index, else None.

        The caller compares `hash` against the bytes it just read: equal means the
        file is byte-identical to the one that already blew up, so re-running the
        parser would burn the same time for the same exception."""
        return self.db.execute(
            "SELECT hash, reason, detail FROM file_failures WHERE path=?", (path,)).fetchone()

    def record_failure(self, path, h, reason, detail="", lang=None):
        """Remember that `path` at content-hash `h` could not be indexed.

        `first_seen` is preserved across repeats so a build can tell a file that
        broke this minute from one that has been silently missing from the graph
        for a month."""
        now = time.time()
        prev = self.db.execute(
            "SELECT first_seen FROM file_failures WHERE path=?", (path,)).fetchone()
        self.db.execute(
            "INSERT OR REPLACE INTO file_failures VALUES (?,?,?,?,?,?,?)",
            (path, h, reason, (detail or "")[:500], lang,
             prev[0] if prev else now, now))

    def clear_failure(self, path):
        self.db.execute("DELETE FROM file_failures WHERE path=?", (path,))

    def failures(self):
        """[(path, hash, reason, detail, lang, first_seen, last_seen)] — every file the
        graph knows it does not contain, including ones no build has touched since."""
        return self.db.execute(
            "SELECT path, hash, reason, detail, lang, first_seen, last_seen "
            "FROM file_failures ORDER BY path").fetchall()

    def record_lang_gap(self, lang, missing):
        """`missing` is a sorted list of 'symbols' / 'relations'. An EMPTY list deletes the
        row: a language whose query file was shipped in a later release must stop being
        reported as broken without anyone having to delete the database."""
        if not missing:
            self.db.execute("DELETE FROM lang_gaps WHERE lang=?", (lang,))
            return
        self.db.execute("INSERT OR REPLACE INTO lang_gaps VALUES (?,?,?)",
                        (lang, ",".join(missing), time.time()))

    def lang_gaps(self):
        """{lang: [missing, ...]} for languages indexed with no symbols and/or no edges."""
        return {r[0]: r[1].split(",") for r in
                self.db.execute("SELECT lang, missing FROM lang_gaps ORDER BY lang")}

    # ---- lifecycle ----

    def close(self):
        """Release the sqlite connection (and its WAL reader lock).

        Nothing here used to close: repo_map_for() built a fresh GraphStore on every
        call and dropped it, so each orchestrator run leaked an open handle on
        graph_<key>.db. Leaked readers hold the WAL back from checkpointing, so the
        -wal file grows without bound, and on Windows the open handle blocks deleting
        or replacing the db at all. Idempotent, so a caller may close a store that a
        context manager already closed."""
        db = getattr(self, "db", None)
        if db is None:
            return
        self.db = None
        try:
            db.commit()
        except Exception:
            pass          # a failed build may leave a broken transaction; still close
        try:
            db.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def __del__(self):
        # Last-resort net for callers that neither close() nor use `with`. Interpreter
        # shutdown can already have torn down the sqlite3 module, and an exception
        # raised in __del__ is printed and swallowed rather than handled, so this must
        # never raise on the way out.
        try:
            self.close()
        except Exception:
            pass

    # ---- queries ----
    def all_files(self):
        return self.db.execute("SELECT path, lang FROM files").fetchall()

    def nodes_in(self, path):
        return self.db.execute(
            "SELECT id,name,qname,kind,parent_id FROM nodes WHERE path=?", (path,)).fetchall()

    def find_by_name(self, name):
        return self.db.execute(
            "SELECT id,path,qname,kind FROM nodes WHERE name=?", (name,)).fetchall()

    def find_by_qname(self, qname):
        return self.db.execute(
            "SELECT id,path,qname,kind FROM nodes WHERE qname=?", (qname,)).fetchall()

    def raw_rels(self, kind=None, paths=None):
        q = "SELECT id,path,lang,kind,module,name,child,line FROM raw_rel"
        where, args = [], []
        if kind:
            where.append("kind=?"); args.append(kind)
        if paths is not None:
            if not paths:
                return []
            where.append("path IN (%s)" % ",".join("?" * len(paths))); args += list(paths)
        if where:
            q += " WHERE " + " AND ".join(where)
        return self.db.execute(q, args).fetchall()

    def counts(self):
        c = lambda t: self.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        return dict(files=c("files"), nodes=c("nodes"), raw=c("raw_rel"), edges=c("edges"))
