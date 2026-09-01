import os
import sqlite3
import time
import threading
import logging
from typing import Optional, List, Dict
try:
    from watchdog.observers import Observer
    from watchdog.events import FileSystemEventHandler
except ImportError:
    Observer = None
    FileSystemEventHandler = object

logger = logging.getLogger(__name__)

_WATCHERS = {}
#: db_paths whose schema has already been created this process. record_change
#: used to open a connection and run CREATE TABLE/INDEX + commit on EVERY call
#: (then open a SECOND connection to do the write), and sync_project calls it
#: once per modified file -- so a sync of N changed files opened ~2N connections
#: and re-ran the DDL N times. The schema only needs creating once.
_INITED = set()
_INIT_LOCK = threading.Lock()

def _get_db_path(project_dir: str) -> str:
    aeve_dir = os.path.join(project_dir, ".aeve")
    os.makedirs(aeve_dir, exist_ok=True)
    return os.path.join(aeve_dir, "file_history.sqlite3")

def _init_db(project_dir: str) -> str:
    db_path = _get_db_path(project_dir)
    with _INIT_LOCK:
        if db_path in _INITED:
            return db_path
        with sqlite3.connect(db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS file_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    filepath TEXT NOT NULL,
                    timestamp REAL NOT NULL,
                    content TEXT NOT NULL
                )
            """)
            # Composite index: every read here filters by filepath and orders by
            # timestamp DESC, so (filepath, timestamp) satisfies both the WHERE
            # and the ORDER BY from one index instead of a filepath scan + sort.
            conn.execute("CREATE INDEX IF NOT EXISTS idx_filepath_ts ON file_history(filepath, timestamp)")
            conn.commit()
        _INITED.add(db_path)
    return db_path

def _record_change_conn(conn, project_dir: str, filepath: str, content: str) -> bool:
    """Append a version on an EXISTING connection. Returns True if a row was
    written (False when identical to the latest). Caller owns the commit, so a
    batch sync can share one connection and commit once."""
    rel_path = os.path.relpath(filepath, project_dir).replace("\\", "/")
    cur = conn.execute("SELECT content FROM file_history WHERE filepath = ? ORDER BY timestamp DESC LIMIT 1", (rel_path,))
    row = cur.fetchone()
    if row and row[0] == content:
        return False
    conn.execute("INSERT INTO file_history (filepath, timestamp, content) VALUES (?, ?, ?)",
                 (rel_path, time.time(), content))
    return True

def record_change(project_dir: str, filepath: str, content: str):
    db_path = _init_db(project_dir)
    with sqlite3.connect(db_path) as conn:
        if _record_change_conn(conn, project_dir, filepath, content):
            conn.commit()

import hashlib

def _hash_content(content: str) -> str:
    return hashlib.sha256(content.encode('utf-8')).hexdigest()

def sync_project(project_dir: str):
    """Scan the project and save any files that were modified, catching offline renames via hash-matching."""
    _init_db(project_dir)
    db_path = _get_db_path(project_dir)
    
    with sqlite3.connect(db_path) as conn:
        # Get the latest timestamp and id for each filepath in DB
        cur = conn.execute("SELECT filepath, MAX(timestamp) FROM file_history GROUP BY filepath")
        last_timestamps = {row[0]: row[1] for row in cur.fetchall()}
        
    current_disk_files = {}
    
    # 1. Gather all current files on disk
    for root, dirs, files in os.walk(project_dir):
        dirs[:] = [d for d in dirs if not d.startswith('.') and d != '__pycache__']
        for f in files:
            if f.startswith('.'):
                continue
            filepath = os.path.join(root, f)
            rel_path = os.path.relpath(filepath, project_dir).replace("\\", "/")
            try:
                current_disk_files[rel_path] = filepath
            except Exception:
                continue

    db_files = set(last_timestamps.keys())
    disk_files_set = set(current_disk_files.keys())
    
    dangling_db_files = db_files - disk_files_set
    new_disk_files = disk_files_set - db_files
    
    # 2. Hash-matching fallback for offline renames
    if dangling_db_files and new_disk_files:
        dangling_hashes = {}
        with sqlite3.connect(db_path) as conn:
            for d_file in dangling_db_files:
                cur = conn.execute("SELECT content FROM file_history WHERE filepath = ? ORDER BY timestamp DESC LIMIT 1", (d_file,))
                row = cur.fetchone()
                if row:
                    dangling_hashes[_hash_content(row[0])] = d_file
                    
        for n_file in list(new_disk_files):
            filepath = current_disk_files[n_file]
            try:
                with open(filepath, "r", encoding="utf-8") as f:
                    content = f.read()
                content_hash = _hash_content(content)
                
                if content_hash in dangling_hashes:
                    old_rel_path = dangling_hashes[content_hash]
                    with sqlite3.connect(db_path) as conn:
                        conn.execute("UPDATE file_history SET filepath = ? WHERE filepath = ?", (n_file, old_rel_path))
                        conn.commit()
                    logger.info(f"Offline rename detected: {old_rel_path} -> {n_file}")
                    
                    # Update our local state so we don't treat it as new anymore
                    last_timestamps[n_file] = last_timestamps.pop(old_rel_path)
                    new_disk_files.remove(n_file)
                    del dangling_hashes[content_hash]
            except Exception:
                continue

    # 3. Normal sync for modifications -- one shared connection, one commit,
    # instead of two fresh connections per changed file via record_change().
    with sqlite3.connect(db_path) as conn:
        changed = False
        for rel_path, filepath in current_disk_files.items():
            try:
                mtime = os.path.getmtime(filepath)
                # A completely new file, or modified since the last record
                if rel_path not in last_timestamps or mtime > last_timestamps[rel_path] + 1:
                    with open(filepath, "r", encoding="utf-8") as file_obj:
                        content = file_obj.read()
                    if _record_change_conn(conn, project_dir, filepath, content):
                        changed = True
            except Exception:
                continue
        if changed:
            conn.commit()

class _ProjectHandler(FileSystemEventHandler):
    def __init__(self, project_dir: str):
        self.project_dir = project_dir
        
    def _handle(self, event):
        if event.is_directory:
            return
        filepath = getattr(event, 'dest_path', event.src_path)
        if ".aeve" in filepath or ".git" in filepath or "__pycache__" in filepath:
            return
            
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                content = f.read()
            record_change(self.project_dir, filepath, content)
        except Exception:
            pass

    def on_modified(self, event):
        self._handle(event)
        
    def on_moved(self, event):
        if event.is_directory:
            return
        src_rel = os.path.relpath(event.src_path, self.project_dir).replace("\\", "/")
        dest_rel = os.path.relpath(event.dest_path, self.project_dir).replace("\\", "/")
        
        # Update history to point to new location
        db_path = _get_db_path(self.project_dir)
        try:
            with sqlite3.connect(db_path) as conn:
                conn.execute("UPDATE file_history SET filepath = ? WHERE filepath = ?", (dest_rel, src_rel))
                conn.commit()
        except Exception:
            pass
        self._handle(event)

def start_watcher(project_dir: str):
    if Observer is None:
        logger.warning("watchdog not installed, file history runtime watcher disabled.")
        return
        
    if project_dir in _WATCHERS:
        return
        
    try:
        sync_project(project_dir)
    except Exception as e:
        logger.error(f"Failed to sync project history: {e}")
        
    try:
        handler = _ProjectHandler(project_dir)
        observer = Observer()
        observer.schedule(handler, project_dir, recursive=True)
        observer.daemon = True
        observer.start()
        _WATCHERS[project_dir] = observer
        logger.info(f"Started file history watcher for {project_dir}")
    except Exception as e:
        logger.error(f"Failed to start file history watcher: {e}")

def rewind_file(project_dir: str, filepath: str, steps_back: int = 1) -> str:
    db_path = _get_db_path(project_dir)
    rel_path = os.path.relpath(filepath, project_dir).replace("\\", "/")
    
    with sqlite3.connect(db_path) as conn:
        cur = conn.execute("SELECT content FROM file_history WHERE filepath = ? ORDER BY timestamp DESC LIMIT ?", 
                           (rel_path, steps_back + 1))
        rows = cur.fetchall()
        
    if not rows or len(rows) <= steps_back:
        return f"Cannot rewind {steps_back} steps. Only {len(rows)} versions exist."
        
    old_content = rows[-1][0]
    
    # Save the current state BEFORE rewinding just in case!
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            current = f.read()
        record_change(project_dir, filepath, current)
    except Exception:
        pass
        
    # Write the old content
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(old_content)
        
    # Record the newly restored content as the latest history point
    record_change(project_dir, filepath, old_content)
    
    return f"Successfully rewound {rel_path} by {steps_back} versions."
import difflib

def get_latest_diff(project_dir: str, filepath: str) -> str:
    db_path = _init_db(project_dir)   # ensure the table exists (fresh project / DB)
    rel_path = os.path.relpath(filepath, project_dir).replace('\\', '/')
    with sqlite3.connect(db_path) as conn:
        cur = conn.execute('SELECT content, timestamp FROM file_history WHERE filepath = ? ORDER BY timestamp DESC LIMIT 2', (rel_path,))
        rows = cur.fetchall()
        
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            disk_content = f.read()
    except Exception:
        disk_content = ""
        
    if not rows:
        return 'No history recorded for this file yet.'
        
    latest_db_content = rows[0][0]
    
    # If the live file is different from the DB, show that diff!
    if disk_content != latest_db_content:
        new_content = disk_content
        old_content = latest_db_content
    else:
        # Otherwise, show what the last saved change was (vs the version before it)
        if len(rows) == 1:
            return 'File has only one recorded state (no changes since it was first tracked).'
        new_content = latest_db_content
        old_content = rows[1][0]
    
    diff = list(difflib.unified_diff(
        old_content.splitlines(keepends=True),
        new_content.splitlines(keepends=True),
        fromfile=f'a/{rel_path}',
        tofile=f'b/{rel_path}',
        n=3
    ))
    if not diff:
        return 'No textual changes detected.'
        
    return ''.join(diff)
