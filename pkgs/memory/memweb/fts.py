"""A NEGATIVE filter over the shortlist, in SQLite FTS5.

The pool is already small. What is left in it is not noise in the sense of
being unrelated -- on this corpus it is fifteen office chairs that all arrived
damaged. Ranking cannot separate them because nothing in the ranked evidence
distinguishes them. An EXCLUSION can, if there is a fact to exclude on.

THE RULE THIS FILE OBEYS: a gate is fatal, a bonus is not. A record is only
dropped when the query states a requirement that the record cannot satisfy --
never because it merely scored low. So `require` is a list of DISJUNCTIONS:
each group is "the record must contain at least one of these", and a group is
only written when the query genuinely asserts it. A wrong group does not
demote the answer, it deletes it, so the survival of the gold record is
measured before anything else in this file is believed.
"""
import os
import re
import sqlite3


def build(corpus, db_path):
    if os.path.exists(db_path):
        os.remove(db_path)
    db = sqlite3.connect(db_path)
    db.execute("CREATE VIRTUAL TABLE mem USING fts5(rid UNINDEXED, body)")
    rows = []
    for name in sorted(os.listdir(corpus)):
        rid = name.split(".")[0]
        rows.append((rid, open(os.path.join(corpus, name),
                               encoding="utf-8", errors="replace").read()))
    db.executemany("INSERT INTO mem(rid, body) VALUES (?, ?)", rows)
    db.commit()
    return db


def _q(group):
    """One disjunction as an FTS5 expression. Terms are quoted, so a term the
    user's phrasing produced can never be read as FTS5 syntax."""
    return "(" + " OR ".join('"%s"' % t.replace('"', '') for t in group) + ")"


def survivors(db, require):
    """Record ids satisfying EVERY group. No groups means no filter, and it
    returns None rather than everything -- an empty requirement must be a
    no-op at the call site, not a silent full scan."""
    if not require:
        return None
    expr = " AND ".join(_q(g) for g in require if g)
    if not expr.strip():
        return None
    cur = db.execute("SELECT rid FROM mem WHERE mem MATCH ?", (expr,))
    return {r[0] for r in cur}
