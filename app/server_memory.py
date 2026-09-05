from fastapi import APIRouter, HTTPException, Query
import asyncio
import os
import sqlite3
import subprocess
import re as _re
from config import DEFAULT_CONFIG

import aeve_server

router = APIRouter()

import sqlite3

def _memory_db_path() -> str:
    from config import get_memory_db_path
    return get_memory_db_path()


def _memory_status_sync() -> dict:
    from memory.sqlite_store import memory_dir_for, write_memory_file
    db = _memory_db_path()
    count, db_ok = 0, False
    mem_dir = memory_dir_for(db)
    # List the memory folder ONCE and index it by id. The backfill below used to
    # call find_memory_file() — an os.listdir() — for EVERY row, i.e.
    # O(rows × files); on a store with thousands of memories that made opening
    # this panel take minutes ("keeps loading"). One listing + a set of known
    # ids makes the whole pass O(rows).
    try:
        files = sorted(f for f in os.listdir(mem_dir) if f.endswith(".md"))
    except OSError:
        files = []
    have_ids = set()
    for _name in files:
        _m = _re.match(r"(\d+)-", _name)
        if _m:
            have_ids.add(int(_m.group(1)))
    try:
        with sqlite3.connect(db) as conn:
            conn.row_factory = sqlite3.Row
            all_ids = [row[0] for row in conn.execute("SELECT id FROM entries")]
            count = len(all_ids)
            db_ok = True
            # Backfill only the entries that still lack a .md file — usually none
            # after the first open. Chunked to respect SQLite's parameter limit.
            missing = [i for i in all_ids if i not in have_ids]
            for _start in range(0, len(missing), 400):
                _chunk = missing[_start:_start + 400]
                _q = ",".join("?" * len(_chunk))
                for r in conn.execute(
                        f"SELECT id, summary, tags, raw_content FROM entries "
                        f"WHERE id IN ({_q})", _chunk).fetchall():
                    write_memory_file(db, r["id"], r["summary"] or "",
                                      r["tags"] or "", r["raw_content"] or "")
            if missing:                      # new files were written — re-list
                try:
                    files = sorted(f for f in os.listdir(mem_dir) if f.endswith(".md"))
                except OSError:
                    pass
    except Exception:
        pass
    try:
        from memory.vector_search import vector_libs_available
        vectors = bool(vector_libs_available())
    except Exception:
        vectors = False
    rules = []
    try:
        active_id = DEFAULT_CONFIG.active_project_id
        project = next((p for p in DEFAULT_CONFIG.projects if p["id"] == active_id), None)
        if project:
            rules_file = os.path.join(aeve_server.project_paths(project)[0], "AEVE_RULES.md")
            if os.path.isfile(rules_file):
                with open(rules_file, "r", encoding="utf-8", errors="replace") as f:
                    rules = [l.strip() for l in f if l.strip().startswith("-")][:50]
    except Exception:
        pass
    return {
        "db_path": db,
        "folder": mem_dir,       # where the .md memory files live
        "files": files,
        "store_ok": db_ok,
        "entries": count,
        "semantic": vectors,     # faiss + sentence-transformers present?
        "rules": rules,          # learned standing instructions (AEVE_RULES.md)
        "enable_hint": ("Semantic search is off. Run \"Enable Aeve Memory "
                        "(optional).bat\" in the Aeve folder (installs faiss + "
                        "sentence-transformers, ~2 GB). Keyword memory works "
                        "either way.") if not vectors else "",
    }


@router.get("/api/memory/status")
async def memory_status():
    return await asyncio.to_thread(_memory_status_sync)


def _memory_entries_sync(q: str, limit: int) -> list:
    out = []
    try:
        with sqlite3.connect(_memory_db_path()) as conn:
            conn.row_factory = sqlite3.Row
            if q:
                try:
                    # Quote each token as a literal phrase (doubling any inner
                    # quote), matching search_fts. Bare tokens let a `*`, `-`,
                    # `"` or `NEAR` in the panel search change the query
                    # semantics or raise an FTS5 syntax error.
                    match = " OR ".join('"%s"' % t.replace('"', '""')
                                        for t in q.split() if t) or f'"{q}"'
                    rows = conn.execute(
                        "SELECT e.id, e.summary, e.tags FROM entries_fts f "
                        "JOIN entries e ON e.id = f.rowid "
                        "WHERE entries_fts MATCH ? ORDER BY rank LIMIT ?",
                        (match, limit)).fetchall()
                except sqlite3.OperationalError:
                    rows = conn.execute(
                        "SELECT id, summary, tags FROM entries "
                        "WHERE summary LIKE ? ORDER BY id DESC LIMIT ?",
                        (f"%{q}%", limit)).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, summary, tags FROM entries ORDER BY id DESC LIMIT ?",
                    (limit,)).fetchall()
            # Index the memory folder ONCE, not once per row — find_memory_file
            # did an os.listdir() per row (O(rows × files)).
            from memory.sqlite_store import memory_dir_for
            file_by_id = {}
            try:
                for _name in os.listdir(memory_dir_for(_memory_db_path())):
                    if _name.endswith(".md"):
                        _m = _re.match(r"(\d+)-", _name)
                        if _m:
                            file_by_id.setdefault(int(_m.group(1)), _name)
            except OSError:
                pass
            for r in rows:
                out.append({"id": r["id"], "summary": r["summary"] or "",
                            "tags": (r["tags"] or "").strip(),
                            "file": file_by_id.get(r["id"])})
    except Exception as e:
        aeve_server.logger.warning(f"memory list failed: {e}")
    return out


@router.get("/api/memory/entries")
async def memory_entries(q: str = Query(""), limit: int = Query(50)):
    return {"entries": await asyncio.to_thread(_memory_entries_sync, q.strip(), min(max(limit, 1), 200))}


@router.get("/api/memory/entries/{entry_id}")
async def memory_entry(entry_id: int):
    def _get():
        with sqlite3.connect(_memory_db_path()) as conn:
            conn.row_factory = sqlite3.Row
            r = conn.execute("SELECT id, summary, tags, raw_content FROM entries WHERE id = ?",
                             (entry_id,)).fetchone()
            return dict(r) if r else None
    row = await asyncio.to_thread(_get)
    if row is None:
        raise HTTPException(status_code=404, detail="Memory entry not found")
    if row.get("raw_content") and len(row["raw_content"]) > 20000:
        row["raw_content"] = row["raw_content"][:20000] + "\n…[truncated]…"
    return row


@router.delete("/api/memory/entries/{entry_id}")
async def memory_delete(entry_id: int):
    # Go through the live pipeline's forget(): a raw `DELETE FROM entries` left
    # the FAISS vector behind, and because _reindex_all's consistency check
    # accepted an index with MORE vectors than rows, the ghost survived forever
    # and every later query could return up to that many unresolvable ids.
    pipe = getattr(getattr(aeve_server.api, "agent", None), "memory_pipeline", None)
    if pipe is not None:
        try:
            ok = await pipe.forget_async(entry_id)
        except Exception as e:
            aeve_server.logger.warning(f"pipeline.forget failed ({e}); raw-delete fallback.")
            ok = None
        if ok:
            return {"status": "deleted"}
        if ok is False:
            raise HTTPException(status_code=404, detail="Memory entry not found")
        # ok is None -> fall through to the raw path below

    def _del():
        from memory.sqlite_store import delete_memory_file
        from memory.db import connect
        with connect(_memory_db_path()) as conn:
            cur = conn.execute("DELETE FROM entries WHERE id = ?", (entry_id,))
            conn.commit()
            n = cur.rowcount
        if n:
            delete_memory_file(_memory_db_path(), entry_id)
            # no live index to update: drop the persisted one so the ghost
            # vector cannot be loaded back on the next start
            base = _memory_db_path() + ".faiss"
            for p in (base, base + ".ids"):
                try:
                    os.remove(p)
                except OSError:
                    pass
        return n
    n = await asyncio.to_thread(_del)
    if n == 0:
        raise HTTPException(status_code=404, detail="Memory entry not found")
    return {"status": "deleted"}


@router.post("/api/memory/open-folder")
async def memory_open_folder():
    """Open the memory folder in the OS file manager (desktop use)."""
    from memory.sqlite_store import memory_dir_for
    folder = memory_dir_for(_memory_db_path())
    try:
        if os.name == "nt":
            os.startfile(folder)                       # noqa: S606 — local app
        else:
            subprocess.Popen(["xdg-open", folder])
        return {"status": "opened", "folder": folder}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
