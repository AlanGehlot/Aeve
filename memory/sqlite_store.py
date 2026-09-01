import sqlite3
import json
import os
import re
import time
from typing import Callable, Dict, List, Optional, Set, Tuple
from memory.db import connect as _connect
from memory.logger import get_logger

logger = get_logger(__name__)

# --------------------------------------------------------------------------- #
# Retention.
#
# Nothing removed a memory. `delete_entry` was reachable only from the Memory
# panel's delete button and `clear()` had no caller at all, so `entries` — and
# the one-markdown-file-per-task mirror beside it — grew for the life of the
# install. That is not merely disk: every added row widens the FTS5 index, the
# FAISS scan and the full-scan selector prompt, so retrieval gets slower and
# less precise the longer the tool is used, which is the opposite of what a
# memory system is for.
#
# Age AND count, not size: bytes are the symptom, but "old" and "too many" are
# what a user can reason about, and both are cheap to evaluate in SQL. The
# defaults are generous on purpose — a year of history and 5,000 memories is
# far beyond any corpus the retrieval design is tuned for (see select.py), so
# an existing install is not silently trimmed the first time it starts.
# --------------------------------------------------------------------------- #

#: Either one set to 0 turns that cap off; both at 0 is the old unbounded
#: behaviour, for an install that genuinely wants to keep everything.
DEFAULT_MAX_ENTRIES = 5000
DEFAULT_MAX_AGE_DAYS = 365

#: Pruning on EVERY insert would put two extra scans in the write path of every
#: finished task. Once every N writes bounds the corpus just as tightly (it can
#: only ever overshoot by N) for 1/N of the cost.
DEFAULT_PRUNE_EVERY = 25

#: Ceiling on the human-readable markdown mirror (memory/*.md), enforced as a
#: directory-level cap that keeps the newest ids and deletes the oldest beyond
#: it.
#:
#: The mirror is a 1:1 reflection of `entries`: add_entry writes one file, prune
#: and clear delete the files of the rows they evict, and — decisively — the
#: Memory panel (aeve_server._memory_status_sync) BACKFILLS a file for every row
#: that lacks one every time it is opened. So the mirror is already bounded by
#: the entry cap; this is the independent backstop that reclaims files with NO
#: surviving row (orphans left by a crash between the row delete and the file
#: unlink).
#:
#: It defaults to the entry cap, not something smaller, ON PURPOSE: set it below
#: DEFAULT_MAX_ENTRIES and every panel open would re-create the very files this
#: just deleted while the next prune deleted them again — thrashing thousands of
#: files, the exact O(rows) panel stall the backfill was rewritten to kill. Lower
#: it only if that backfill is bounded in step. 0 turns it off.
DEFAULT_MAX_MEMORY_FILES = DEFAULT_MAX_ENTRIES

#: A tag that makes a memory permanent. Retention must never remove something
#: the user pinned, and never a standing instruction: directives live in
#: AEVE_RULES.md, but anything mirrored into `entries` under one of these tags
#: is a rule rather than a record of a task, and deleting a rule silently
#: changes how every later run behaves.
PROTECTED_TAGS: Set[str] = {"pinned", "pin", "keep", "directive", "permanent"}

#: Words stripped from an FTS query before it is ORed together.
#:
#: `search_fts` builds `"tok1" OR "tok2" OR ...` over every token in the user's
#: sentence. A question like "try again last task from where you left it"
#: therefore ORs nine near-useless terms - and because every summary used to
#: begin with the literal string "Task:", the single most common token in the
#: corpus was also one of the query terms. The whole corpus became the
#: candidate pool and the entire ranking decision fell through to stage 2.
_FTS_STOPWORDS: Set[str] = {
    "a", "about", "again", "all", "also", "am", "an", "and", "any", "are",
    "as", "at", "back", "be", "because", "been", "before", "being", "but",
    "by", "can", "could", "did", "do", "does", "doing", "done", "for", "from",
    "further", "had", "has", "have", "he", "her", "here", "him", "his", "how",
    "i", "if", "in", "into", "is", "it", "its", "just", "last", "left", "let",
    "like", "make", "me", "more", "most", "my", "no", "nor", "not", "now",
    "of", "off", "on", "once", "one", "only", "or", "other", "our", "out",
    "over", "own", "please", "same", "she", "should", "so", "some", "still",
    "such", "than", "that", "the", "their", "them", "then", "there", "these",
    "they", "this", "those", "through", "to", "too", "try", "under", "until",
    "up", "us", "use", "very", "want", "was", "we", "were", "what", "when",
    "where", "which", "while", "who", "why", "will", "with", "would", "you",
    "your",
}


# --------------------------------------------------------------------------- #
# Human-readable mirror: every memory is ALSO written as a markdown file in a
# `memory/` folder next to the database (~/.aeve/memory by default), so what
# Aeve remembers is plain files you can open, grep and delete — the database
# stays the engine's search index.
# --------------------------------------------------------------------------- #

def memory_dir_for(db_path: str) -> str:
    d = os.path.join(os.path.dirname(os.path.abspath(db_path)) or ".", "memory")
    os.makedirs(d, exist_ok=True)
    return d


def _slug(text: str, max_len: int = 48) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", (text or "").strip()).strip("-").lower()
    return (s[:max_len].rstrip("-")) or "memory"


def memory_file_path(db_path: str, entry_id: int, summary: str = "") -> str:
    return os.path.join(memory_dir_for(db_path), f"{entry_id:04d}-{_slug(summary)}.md")


def find_memory_file(db_path: str, entry_id: int) -> Optional[str]:
    """Locate an entry's file by its id prefix, whatever the slug says."""
    d = memory_dir_for(db_path)
    prefix = f"{entry_id:04d}-"
    try:
        for name in os.listdir(d):
            if name.startswith(prefix) and name.endswith(".md"):
                return os.path.join(d, name)
    except OSError:
        pass
    return None


def write_memory_file(db_path: str, entry_id: int, summary: str,
                      tags: str, raw_content: str) -> Optional[str]:
    try:
        path = memory_file_path(db_path, entry_id, summary)
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"# Memory #{entry_id}\n\n")
            f.write(f"**Summary:** {summary or '(none)'}\n\n")
            if tags:
                f.write(f"**Tags:** {tags}\n\n")
            f.write("---\n\n")
            f.write(raw_content or "")
            if raw_content and not raw_content.endswith("\n"):
                f.write("\n")
        return path
    except OSError as e:
        logger.warning(f"Could not write memory file for #{entry_id}: {e}")
        return None


def delete_memory_file(db_path: str, entry_id: int) -> None:
    path = find_memory_file(db_path, entry_id)
    if path:
        try:
            os.unlink(path)
        except OSError:
            pass


def delete_memory_files(db_path: str, entry_ids) -> int:
    """Delete many mirrors with ONE directory listing.

    find_memory_file() is an os.listdir(), so the obvious loop is
    O(ids x files) — the same shape that made the Memory panel take minutes to
    open before it was indexed once. Retention deletes in batches by design, so
    it is exactly the caller that must not use the loop.
    """
    ids = {int(i) for i in entry_ids}
    if not ids:
        return 0
    d = memory_dir_for(db_path)
    removed = 0
    try:
        names = os.listdir(d)
    except OSError:
        return 0
    for name in names:
        if not name.endswith(".md"):
            continue
        m = re.match(r"(\d+)-", name)
        if not m or int(m.group(1)) not in ids:
            continue
        try:
            os.unlink(os.path.join(d, name))
            removed += 1
        except OSError:
            pass
    return removed


def prune_memory_dir(db_path: str, max_files: int) -> int:
    """Cap the markdown mirror directory at the newest `max_files` files.

    Mirror files are named `<id>-<slug>.md` with a zero-padded, monotonically
    increasing entry id (memory_file_path), so a higher id prefix is a strictly
    newer memory — the same id-as-recency proxy the vector index uses — and
    "keep the newest N" is exactly "keep the N highest ids on disk". The oldest
    beyond the cap go first, which are the orphans of long-since-pruned rows.
    Returns how many were removed, and reuses delete_memory_files so the whole
    batch costs ONE directory listing rather than one per file. 0 / negative
    `max_files` is off.
    """
    if not max_files or max_files <= 0:
        return 0
    d = memory_dir_for(db_path)
    try:
        names = os.listdir(d)
    except OSError:
        return 0
    ids = []
    for name in names:
        if not name.endswith(".md"):
            continue
        m = re.match(r"(\d+)-", name)
        if m:
            ids.append(int(m.group(1)))
    if len(ids) <= max_files:
        return 0
    ids.sort(reverse=True)                 # newest (highest id) first
    victims = ids[max_files:]              # everything past the newest N
    removed = delete_memory_files(db_path, victims)
    if removed:
        logger.info(f"Memory mirror capped at {max_files} file(s); "
                    f"removed {removed} older mirror file(s).")
    return removed


class SQLiteStore:
    def __init__(self, filepath: str = "aeve_memory.db",
                 max_entries: int = DEFAULT_MAX_ENTRIES,
                 max_age_days: int = DEFAULT_MAX_AGE_DAYS,
                 prune_every: int = DEFAULT_PRUNE_EVERY,
                 max_memory_files: int = DEFAULT_MAX_MEMORY_FILES):
        self.filepath = filepath
        self.max_entries = max_entries
        self.max_age_days = max_age_days
        self.prune_every = prune_every
        self.max_memory_files = max_memory_files
        self._writes_since_prune = 0
        #: Called with the ids retention removed. The FAISS index lives in
        #: MemoryPipeline, not here, and a vector whose row is gone comes back
        #: from search() as an id get_entry() cannot resolve — a silent hole in
        #: the context with no error anywhere (the bug pipeline.forget() was
        #: written for). Nothing registers a callback yet, so eviction currently
        #: relies on _reindex_all's row-count check to rebuild on next start.
        self.on_evict: List[Callable[[List[int]], None]] = []
        self._init_db()

    def _init_db(self):
        """Initializes the SQLite database with standard and FTS5 tables."""
        parent_dir = os.path.dirname(self.filepath)
        if parent_dir:
            os.makedirs(parent_dir, exist_ok=True)
            
        with _connect(self.filepath) as conn:
            cursor = conn.cursor()
            # Standard table storing exact data and raw embeddings (as JSON string)
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS entries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    summary TEXT,
                    tags TEXT,
                    raw_content TEXT,
                    embeddings TEXT,
                    created_at REAL,
                    project_id TEXT,
                    conversation_id TEXT,
                    pinned INTEGER DEFAULT 0
                )
            ''')
            self._migrate_scope_columns(cursor)
            # Retention orders by created_at on a table that only ever had an
            # index on the primary key, so both prune passes would be full scans
            # of the very corpus they exist to keep small. list_summaries'
            # ORDER BY gets it for free. Best-effort: an index is an
            # optimisation, and failing to build one must not stop the store
            # from opening.
            try:
                cursor.execute("CREATE INDEX IF NOT EXISTS idx_entries_created "
                               "ON entries(created_at)")
            except sqlite3.Error as e:
                logger.warning(f"Could not index entries.created_at: {e}")

            # FTS5 virtual table for incremental BM25 search.
            # raw_content is indexed as well as the summary line: a one-line
            # summary carries almost no keyword signal, which made stage 1
            # recall poor no matter how good the fusion was.
            cursor.execute('''
                CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(
                    summary,
                    tags,
                    raw_content,
                    content='entries',
                    content_rowid='id'
                )
            ''')

            # Triggers keeping the FTS index synced with the base table.
            cursor.execute('''
                CREATE TRIGGER IF NOT EXISTS entries_ai AFTER INSERT ON entries BEGIN
                    INSERT INTO entries_fts(rowid, summary, tags, raw_content)
                    VALUES (new.id, new.summary, new.tags, new.raw_content);
                END;
            ''')
            cursor.execute('''
                CREATE TRIGGER IF NOT EXISTS entries_ad AFTER DELETE ON entries BEGIN
                    INSERT INTO entries_fts(entries_fts, rowid, summary, tags, raw_content)
                    VALUES('delete', old.id, old.summary, old.tags, old.raw_content);
                END;
            ''')
            cursor.execute('''
                CREATE TRIGGER IF NOT EXISTS entries_au AFTER UPDATE ON entries BEGIN
                    INSERT INTO entries_fts(entries_fts, rowid, summary, tags, raw_content)
                    VALUES('delete', old.id, old.summary, old.tags, old.raw_content);
                    INSERT INTO entries_fts(rowid, summary, tags, raw_content)
                    VALUES (new.id, new.summary, new.tags, new.raw_content);
                END;
            ''')
            self._migrate_fts(cursor)
            conn.commit()

    @staticmethod
    def _migrate_scope_columns(cursor):
        """
        Add created_at / project_id / conversation_id to an existing database.

        Their absence was not a cosmetic gap. Without a timestamp there is no
        way to answer a recency question or to break a tie between two equally
        similar memories - and for an assistant, "most recent relevant" beats
        "most similar" most of the time. Without project_id, work from one
        project surfaces while you are in another. Neither is recoverable after
        the fact, so the columns go in before they are needed.

        These are additive ALTERs on the base table only. FTS is derived data
        and does not index them, so no rebuild is required.
        """
        try:
            cols = {r[1] for r in cursor.execute("PRAGMA table_info(entries)")}
        except Exception:
            return
        for name, decl in (("created_at", "REAL"),
                           ("project_id", "TEXT"),
                           ("conversation_id", "TEXT"),
                           # which model produced `embeddings`, so a model swap
                           # re-encodes rather than reusing an incompatible
                           # vector (item 6). NULL on old rows -> treated as
                           # "unknown model" -> re-encoded on next rebuild.
                           ("embedding_model", "TEXT"),
                           # retention's opt-out. NULL on an old row reads as
                           # "not pinned", which is the right default: a memory
                           # nobody has marked is a record of a finished task,
                           # not something the user asked to keep.
                           ("pinned", "INTEGER DEFAULT 0")):
            if name not in cols:
                logger.info(f"Adding entries.{name} to the memory database.")
                cursor.execute(f"ALTER TABLE entries ADD COLUMN {name} {decl}")

    @staticmethod
    def _migrate_fts(cursor):
        """
        Older databases have an entries_fts without raw_content. FTS content is
        derived data, so it is safe to drop and rebuild from `entries`.
        """
        try:
            cols = [r[1] for r in cursor.execute("PRAGMA table_info(entries_fts)")]
        except Exception:
            return
        if "raw_content" in cols:
            return
        logger.info("Migrating entries_fts to include raw_content...")
        for t in ("entries_ai", "entries_ad", "entries_au"):
            cursor.execute(f"DROP TRIGGER IF EXISTS {t}")
        cursor.execute("DROP TABLE IF EXISTS entries_fts")
        cursor.execute("""CREATE VIRTUAL TABLE entries_fts USING fts5(
                summary, tags, raw_content, content='entries', content_rowid='id')""")
        cursor.execute("""CREATE TRIGGER entries_ai AFTER INSERT ON entries BEGIN
                INSERT INTO entries_fts(rowid, summary, tags, raw_content)
                VALUES (new.id, new.summary, new.tags, new.raw_content); END;""")
        cursor.execute("""CREATE TRIGGER entries_ad AFTER DELETE ON entries BEGIN
                INSERT INTO entries_fts(entries_fts, rowid, summary, tags, raw_content)
                VALUES('delete', old.id, old.summary, old.tags, old.raw_content); END;""")
        cursor.execute("""CREATE TRIGGER entries_au AFTER UPDATE ON entries BEGIN
                INSERT INTO entries_fts(entries_fts, rowid, summary, tags, raw_content)
                VALUES('delete', old.id, old.summary, old.tags, old.raw_content);
                INSERT INTO entries_fts(rowid, summary, tags, raw_content)
                VALUES (new.id, new.summary, new.tags, new.raw_content); END;""")
        cursor.execute("INSERT INTO entries_fts(entries_fts) VALUES('rebuild')")
        logger.info("entries_fts migration complete.")

    def count(self) -> int:
        with _connect(self.filepath) as conn:
            return conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]

    def set_embeddings(self, mapping, model: Optional[str] = None):
        """
        Persist embeddings generated during an index rebuild, tagged with the
        model that produced them so a later model swap re-encodes them.

        Without this, losing the .faiss file means re-encoding the entire
        history from scratch on the next start.
        """
        if not mapping:
            return 0
        with _connect(self.filepath) as conn:
            conn.executemany(
                "UPDATE entries SET embeddings = ?, embedding_model = ? WHERE id = ?",
                [(json.dumps(v), model, k) for k, v in mapping.items()])
            conn.commit()
        return len(mapping)

    def delete_entry(self, entry_id: int) -> bool:
        """Delete one entry. FTS5 stays in sync via the triggers."""
        with _connect(self.filepath) as conn:
            cur = conn.execute("DELETE FROM entries WHERE id = ?", (entry_id,))
            conn.commit()
            deleted = cur.rowcount > 0
        if deleted:
            delete_memory_file(self.filepath, entry_id)
        return deleted

    def get_entries(self, ids):
        """
        Fetch just these rows.

        get_all_summaries_and_tags() pulls the whole corpus - summaries, tags
        and raw_content - into memory on every query, which is fine at forty
        entries and ruinous at forty thousand.
        """
        ids = list(ids)
        if not ids:
            return {}
        q = ",".join("?" * len(ids))
        out = {}
        with _connect(self.filepath) as conn:
            for rid, summary, tags, raw in conn.execute(
                    f"SELECT id, summary, tags, raw_content FROM entries WHERE id IN ({q})",
                    ids):
                # tags are stored space-joined by add_entry, and get_entry
                # reads them back with .split(). Splitting on "," here returned
                # the whole string as a single tag - masked only because
                # build_doc re-joins the list with spaces before scoring.
                out[rid] = {"summary": summary or "",
                            "tags": (tags or "").split(),
                            "raw_content": raw or ""}
        return out

    def clear(self):
        """Safely resets the store contents."""
        with _connect(self.filepath) as conn:
            cursor = conn.cursor()
            ids = [r[0] for r in cursor.execute("SELECT id FROM entries")]
            cursor.execute("DELETE FROM entries")
            # Deleting from standard table triggers FTS5 delete automatically
            conn.commit()
        # ...but nothing deletes the markdown mirror, so a "reset" store used to
        # leave the whole history sitting in memory/*.md, and the Memory panel
        # backfills a row from any file it finds. Clearing has to clear both.
        delete_memory_files(self.filepath, ids)
        self._announce_evicted(ids)
        if ids:
            logger.info(f"Memory cleared: {len(ids)} entr(ies) removed.")
        return len(ids)

    # ----------------------------------------------------------- retention
    def set_pinned(self, entry_id: int, pinned: bool = True) -> bool:
        """Mark an entry exempt from retention (or un-mark it)."""
        with _connect(self.filepath) as conn:
            cur = conn.execute("UPDATE entries SET pinned = ? WHERE id = ?",
                               (1 if pinned else 0, entry_id))
            conn.commit()
        return cur.rowcount > 0

    @staticmethod
    def _is_protected(tags: Optional[str]) -> bool:
        """A pin the user expressed as a TAG rather than as the column.

        Tags are the only handle the agent and the summarizer have — they cannot
        set a column — so a memory tagged `directive` or `pinned` has to survive
        retention exactly as a column-pinned one does. Getting this wrong
        deletes a standing instruction, which does not fail loudly: every later
        run just quietly stops obeying a rule the user still sees in the UI.
        """
        return bool(PROTECTED_TAGS.intersection((tags or "").lower().split()))

    def _announce_evicted(self, ids: List[int]) -> None:
        for hook in list(self.on_evict):
            try:
                hook(list(ids))
            except Exception as e:      # a stale index is bad; a failed save is worse
                logger.warning(f"Memory eviction hook failed: {e}")

    def prune(self, max_entries: Optional[int] = None,
              max_age_days: Optional[int] = None,
              dry_run: bool = False) -> List[int]:
        """
        Enforce the retention policy. Returns the ids removed (or, with
        `dry_run`, the ids that would be).

        Age first, then count, because they answer different questions: age
        removes what has stopped being true about the project, count is the
        backstop for a corpus that grows faster than it ages.

        Pinned entries and entries tagged with a PROTECTED_TAGS word are skipped
        by both passes, but they still COUNT toward the cap. That is deliberate:
        with 5,000 pins the cap is simply full and retention stops, which is a
        store that has grown past its budget — never a store that starts
        deleting the things the user marked as the ones to keep.

        Rows with no created_at (written before that column existed) are never
        aged out — an unknown timestamp is not evidence of being old — but they
        do sort first under the count cap, which is the right guess.
        """
        max_entries = self.max_entries if max_entries is None else max_entries
        max_age_days = self.max_age_days if max_age_days is None else max_age_days

        victims: List[int] = []
        seen: Set[int] = set()
        with _connect(self.filepath) as conn:
            if max_age_days and max_age_days > 0:
                cutoff = time.time() - max_age_days * 86400.0
                for rid, tags in conn.execute(
                        "SELECT id, tags FROM entries "
                        "WHERE created_at IS NOT NULL AND created_at < ? "
                        "AND COALESCE(pinned, 0) = 0 "
                        "ORDER BY created_at ASC", (cutoff,)):
                    if not self._is_protected(tags):
                        victims.append(rid)
                        seen.add(rid)

            if max_entries and max_entries > 0:
                total = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
                overflow = total - len(seen) - max_entries
                if overflow > 0:
                    # Over-fetch: protected rows are filtered in Python (tags are
                    # a space-joined string, so "is one of these words" is not a
                    # thing SQL should be asked to do), and each one skipped
                    # would otherwise leave the cap unmet.
                    target = len(victims) + overflow
                    for rid, tags in conn.execute(
                            "SELECT id, tags FROM entries "
                            "WHERE COALESCE(pinned, 0) = 0 "
                            "ORDER BY created_at ASC, id ASC LIMIT ?",
                            (overflow * 2 + 32,)):
                        if len(victims) >= target:
                            break
                        if rid not in seen and not self._is_protected(tags):
                            victims.append(rid)

            if dry_run or not victims:
                return victims

            q = ",".join("?" * len(victims))
            # one statement, so the entries_ad trigger keeps FTS5 in step; a raw
            # multi-connection delete loop is how the index and the table drift
            conn.execute(f"DELETE FROM entries WHERE id IN ({q})", victims)
            conn.commit()

        delete_memory_files(self.filepath, victims)
        self._announce_evicted(victims)
        logger.info(f"Memory retention evicted {len(victims)} entr(ies) "
                    f"(age > {max_age_days}d or over {max_entries}): "
                    f"{victims[:20]}{' ...' if len(victims) > 20 else ''}")
        return victims

    def _maybe_prune(self) -> None:
        """Retention lives in the store, not at the call sites: every writer
        would otherwise have to remember to enforce it, and the one that forgot
        would be the one running unattended."""
        if not self.prune_every or self.prune_every <= 0:
            return
        self._writes_since_prune += 1
        if self._writes_since_prune < self.prune_every:
            return
        self._writes_since_prune = 0
        try:
            self.prune()
            # The mirror cap runs AFTER prune() and independently of its result:
            # prune() has already deleted the files of any evicted rows, so what
            # remains is the live set plus any orphans, and the mirror can sit
            # over its ceiling on a pass that evicted no rows at all. Keyed off
            # the directory, never prune()'s victim list.
            prune_memory_dir(self.filepath, self.max_memory_files)
        except Exception as e:
            # Deliberately broad: this runs at the END of add_entry, so anything
            # that escapes here would fail a write that has already succeeded and
            # lose the caller the entry id it needs. Nothing retention can do is
            # worth that.
            logger.warning(f"Memory retention pass failed: {e}")

    def add_entry(self, summary: str, tags: List[str], raw_content: str,
                  embeddings: Optional[List[float]] = None,
                  project_id: Optional[str] = None,
                  conversation_id: Optional[str] = None,
                  created_at: Optional[float] = None,
                  embedding_model: Optional[str] = None) -> int:
        """Inserts an entry. FTS5 index is updated automatically via trigger."""
        tags = list(tags or [])[:8]
        tags_str = " ".join(tags)
        emb_str = json.dumps(embeddings) if embeddings else None
        created_at = created_at if created_at is not None else time.time()

        with _connect(self.filepath) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO entries (summary, tags, raw_content, embeddings,
                                     created_at, project_id, conversation_id,
                                     embedding_model)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''', (summary, tags_str, raw_content, emb_str,
                  created_at, project_id, conversation_id, embedding_model))
            conn.commit()
            new_id = cursor.lastrowid
        # mirror to a readable file in the memory/ folder (best-effort)
        write_memory_file(self.filepath, new_id, summary, tags_str, raw_content)
        # after the write, never before: an insert that trips the cap must still
        # survive its own prune pass, and it is the newest row so it always does
        self._maybe_prune()
        return new_id

    def get_entry(self, entry_id: int) -> Optional[dict]:
        with _connect(self.filepath) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM entries WHERE id = ?", (entry_id,))
            row = cursor.fetchone()
            if row:
                d = dict(row)
                d['embeddings'] = json.loads(d['embeddings']) if d['embeddings'] else None
                d['tags'] = d['tags'].split() if d['tags'] else []
                return d
            return None

    def get_all_summaries_and_tags(self) -> Dict[int, dict]:
        """
        Everything the vector index needs to rebuild itself.

        raw_content is included now. The embedder used to see only summary +
        tags while FTS indexed the body as well, so the two halves of the
        hybrid search ranked different documents and the dense side could never
        recall an entry on the strength of its contents. See memory/doc.py.
        """
        with _connect(self.filepath) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT id, summary, tags, raw_content, embeddings, "
                           "embedding_model FROM entries")
            results = {}
            for row in cursor.fetchall():
                d = dict(row)
                results[d['id']] = {
                    "summary": d['summary'],
                    "tags": d['tags'].split() if d['tags'] else [],
                    "raw_content": d['raw_content'] or "",
                    "embeddings": json.loads(d['embeddings']) if d['embeddings'] else None,
                    "embedding_model": d['embedding_model'],
                }
            return results

    def list_summaries(self, project_id: Optional[str] = None,
                       exclude_conversation_id: Optional[str] = None,
                       ids: Optional[List[int]] = None,
                       limit: Optional[int] = None,
                       exclude_conversation_after: Optional[float] = None,
                       raw_chars: int = 0
                       ) -> List[dict]:
        """
        id + summary + tags + created_at for the selector, and nothing else.

        Deliberately NOT get_all_summaries_and_tags: that one pulls
        raw_content and the JSON-decoded embedding for every row, which is
        hundreds of megabytes at scale and is pure waste here — the selector
        reads one line per memory and then fetches only the handful it picks.

        `raw_chars` > 0 adds a body EXCERPT, truncated in SQL so the cost is
        bounded by rows x raw_chars instead of by the size of the corpus. Only
        the embedding path needs it, and it genuinely needs it: an ordering
        computed over summary + tags gets RRF-fused with an FTS5 ordering
        computed over summary + tags + raw_content, and RRF assumes both rank
        the same corpus (memory/doc.py). Callers that only render one line per
        memory must leave this at 0.

        Scoping is in SQL, and ordered newest-first so that a truncating
        `limit` drops the oldest rather than an arbitrary slice.

        `exclude_conversation_after` narrows the conversation exclusion to a
        time window: with it set, only THIS conversation's entries created at or
        after that timestamp are hidden (they are still verbatim in working
        memory); its older entries — elided from working memory — remain
        retrievable. Without it, the whole conversation is excluded, as before.
        """
        where, params = [], []
        if project_id:
            where.append("(project_id = ? OR project_id IS NULL)")
            params.append(project_id)
        if exclude_conversation_id:
            if exclude_conversation_after is None:
                where.append("(conversation_id IS NULL OR conversation_id != ?)")
                params.append(exclude_conversation_id)
            else:
                # keep this conversation's OLD (elided) entries; drop only the
                # recent ones still present verbatim in the prompt
                where.append("(conversation_id IS NULL OR conversation_id != ? "
                             "OR created_at < ?)")
                params.extend([exclude_conversation_id, exclude_conversation_after])
        if ids:
            where.append(f"id IN ({','.join('?' * len(ids))})")
            params.extend(ids)

        cols = "id, summary, tags, created_at"
        # the substr placeholder sits in the SELECT list, so its value has to
        # lead the parameter tuple — appending it would bind it to the WHERE
        # clause instead and scope every query to a number
        head: List[object] = []
        if raw_chars and raw_chars > 0:
            cols += ", substr(raw_content, 1, ?)"
            head.append(int(raw_chars))

        sql = f"SELECT {cols} FROM entries"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY created_at DESC, id DESC"
        if limit:
            sql += " LIMIT ?"
            params.append(limit)

        with _connect(self.filepath) as conn:
            rows = conn.execute(sql, head + params).fetchall()
        out = []
        for r in rows:
            d = {"id": r[0], "summary": r[1] or "",
                 "tags": (r[2] or "").split(), "created_at": r[3]}
            # absent rather than empty when not requested: build_embed_doc reads
            # this key, and an always-present "" would let a caller that forgot
            # raw_chars quietly rebuild the summary-only document this parameter
            # exists to retire
            if raw_chars and raw_chars > 0:
                d["raw_content"] = r[4] or ""
            out.append(d)
        return out

    @staticmethod
    def _fts_tokens(query: str) -> List[str]:
        """Content-bearing terms only, so the OR does not match the world."""
        cleaned = "".join(c if c.isalnum() else " " for c in (query or ""))
        tokens = [t for t in cleaned.split()
                  if len(t) > 1 and t.lower() not in _FTS_STOPWORDS]
        # If the query was ENTIRELY stopwords ("what did we do again?"), return
        # nothing and let the dense side answer alone. The old fallback dropped
        # the stopword filter and ORed the highest-frequency terms in the whole
        # corpus, returning a near-arbitrary top-20 that then entered RRF with
        # EQUAL weight to the dense results — poisoning the fusion rather than
        # abstaining. memory/query.py already rewrites most such utterances.
        return tokens

    def search_fts(self, query: str, top_k: int = 10,
                   project_id: Optional[str] = None,
                   exclude_conversation_id: Optional[str] = None,
                   exclude_conversation_after: Optional[float] = None
                   ) -> List[Tuple[int, float]]:
        """
        BM25 keyword search over FTS5.

        Returns [(id, score)] with higher = better; FTS5's bm25() is negative
        and more-negative-is-better, so it is negated here.

        Scoping is applied in SQL rather than after the LIMIT. Filtering
        afterwards would silently return fewer than top_k results whenever the
        best matches belonged to another project.

        `exclude_conversation_after` has the same meaning as in list_summaries:
        set it to keep this conversation's older (elided-from-working-memory)
        entries while still hiding the recent ones still shown verbatim.
        """
        tokens = self._fts_tokens(query)
        if not tokens:
            return []

        fts_query = " OR ".join(f'"{t}"' for t in tokens)

        where = ["entries_fts MATCH ?"]
        params: List[object] = [fts_query]
        if project_id:
            where.append("(e.project_id = ? OR e.project_id IS NULL)")
            params.append(project_id)
        if exclude_conversation_id:
            if exclude_conversation_after is None:
                where.append("(e.conversation_id IS NULL OR e.conversation_id != ?)")
                params.append(exclude_conversation_id)
            else:
                where.append("(e.conversation_id IS NULL OR e.conversation_id != ? "
                             "OR e.created_at < ?)")
                params.extend([exclude_conversation_id, exclude_conversation_after])
        params.append(top_k)

        sql = f'''
            SELECT entries_fts.rowid, bm25(entries_fts) AS score
            FROM entries_fts
            JOIN entries e ON e.id = entries_fts.rowid
            WHERE {" AND ".join(where)}
            ORDER BY score ASC
            LIMIT ?
        '''
        try:
            with _connect(self.filepath) as conn:
                rows = conn.execute(sql, params).fetchall()
            results = [(r[0], -r[1]) for r in rows]
            if results:
                logger.debug(f"FTS5 found {len(results)} candidates. "
                             f"Top score: {results[0][1]:.2f}")
            return results
        except Exception as e:
            logger.error(f"FTS5 Search Error: {e}")
            return []

    def scope_of(self, ids) -> Dict[int, dict]:
        """created_at / project_id / conversation_id for a set of ids."""
        ids = list(ids)
        if not ids:
            return {}
        q = ",".join("?" * len(ids))
        out = {}
        try:
            with _connect(self.filepath) as conn:
                for rid, created, pid, cid in conn.execute(
                        f"SELECT id, created_at, project_id, conversation_id "
                        f"FROM entries WHERE id IN ({q})", ids):
                    out[rid] = {"created_at": created, "project_id": pid,
                                "conversation_id": cid}
        except sqlite3.Error as e:
            logger.warning(f"Could not read entry scope: {e}")
        return out
