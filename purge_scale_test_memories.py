"""
Purge the scale-test junk from an Aeve memory store  (review 2026-08-20, item #16).

The stress test (stress_1000.py) left ~1000 `generic-maintenance-task-*` entries
in the store. Retention won't remove them (DEFAULT_MAX_ENTRIES=5000, prunes
oldest-first, so the newest junk is the LAST to go), and on vague queries they
match at near-identical BM25 and crowd real memories out of the pool.

SAFE BY DEFAULT: this is a DRY RUN unless you pass --apply. Stop Aeve first so
the DB isn't being written concurrently. Pinned entries are never deleted. After
a purge, the FTS index is kept in sync by the store's own delete triggers, and
the FAISS vector index self-heals on the next query (its row-count check rebuilds
on a mismatch) -- so no extra step is needed.

Usage:
    python purge_scale_test_memories.py                 # dry run, auto-locate DB
    python purge_scale_test_memories.py --db PATH        # dry run on a specific DB
    python purge_scale_test_memories.py --db PATH --apply   # actually delete
"""
import argparse
import glob
import os
import sqlite3
import sys

#: The scale-test marker. Entries whose summary/tags/raw_content contain this are
#: the junk. Kept as one literal so a real memory that merely mentions
#: "maintenance" is never matched.
MARKER = "generic-maintenance-task"


def _candidate_dbs():
    """Likely memory-store locations, best-effort. Adjust --db if yours differs."""
    here = os.path.dirname(os.path.abspath(__file__))
    cands = [
        os.path.join(here, ".aeve", "aeve_memory.db"),
        os.path.join(os.path.expanduser("~"), ".aeve", "aeve_memory.db"),
    ]
    # any *.aeve/aeve_memory.db under the repo, plus the scale-test DB itself
    cands += glob.glob(os.path.join(here, "**", "aeve_memory.db"), recursive=True)
    cands += glob.glob(os.path.join(here, "test_1000_memories.db"))
    seen, out = set(), []
    for c in cands:
        c = os.path.abspath(c)
        if c not in seen and os.path.exists(c):
            seen.add(c)
            out.append(c)
    return out


def _table_has_column(conn, table, col):
    return any(r[1] == col for r in conn.execute(f"PRAGMA table_info({table})"))


def purge(db_path, apply=False):
    if not os.path.exists(db_path):
        print(f"  ! not found: {db_path}")
        return 0
    conn = sqlite3.connect(db_path)
    try:
        has_entries = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='entries'"
        ).fetchone()
        if not has_entries:
            print(f"  ! no 'entries' table in {db_path} (not a memory store); skipping")
            return 0
        like = f"%{MARKER}%"
        where = ("(summary LIKE ? OR tags LIKE ? OR raw_content LIKE ?)")
        params = [like, like, like]
        if _table_has_column(conn, "entries", "pinned"):
            where += " AND COALESCE(pinned, 0) = 0"

        n = conn.execute(f"SELECT COUNT(*) FROM entries WHERE {where}", params).fetchone()[0]
        total = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
        print(f"  {db_path}")
        print(f"    matches: {n} of {total} entries")
        for row in conn.execute(
                f"SELECT id, substr(COALESCE(summary,''),1,70) FROM entries "
                f"WHERE {where} LIMIT 5", params):
            print(f"      e.g. id={row[0]}: {row[1]!r}")

        if apply and n:
            conn.execute(f"DELETE FROM entries WHERE {where}", params)
            conn.commit()
            print(f"    DELETED {n} junk entries.")
            try:
                conn.execute("VACUUM")
            except sqlite3.Error:
                pass
        elif n:
            print("    (dry run -- re-run with --apply to delete)")
        return n
    finally:
        conn.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", help="path to the memory store (aeve_memory.db)")
    ap.add_argument("--apply", action="store_true",
                    help="actually delete (default is a dry run)")
    args = ap.parse_args()

    dbs = [args.db] if args.db else _candidate_dbs()
    if not dbs:
        print("No memory DB found. Pass one explicitly with --db PATH.")
        sys.exit(1)

    print(("APPLYING" if args.apply else "DRY RUN") + f" -- marker {MARKER!r}\n")
    grand = 0
    for db in dbs:
        grand += purge(db, apply=args.apply)
    print(f"\nTotal matched{' and deleted' if args.apply else ''}: {grand}")
    if not args.apply and grand:
        print("Re-run with --apply (and Aeve stopped) to remove them.")


if __name__ == "__main__":
    main()
