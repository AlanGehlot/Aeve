"""
One place that opens a SQLite connection the right way.

Every store and every server handler that touches the memory database used a
bare `sqlite3.connect(path)`: the default rollback journal plus no busy timeout
means that the moment two connections (a running task's write and a panel read,
say) contend, one gets an immediate `database is locked` — which `get_context`
swallows into `""`, so a lock looks exactly like "no memories found".

WAL lets readers and a writer proceed concurrently, and a busy timeout makes a
contended writer wait instead of failing. `synchronous=NORMAL` is the standard,
safe-under-WAL durability setting.
"""
from __future__ import annotations

import sqlite3


def connect(path: str, timeout: float = 5.0) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=timeout)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA synchronous=NORMAL")
    except sqlite3.Error:
        pass          # a read-only fs or an odd VFS: fall back to defaults
    return conn
