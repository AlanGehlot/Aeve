"""Make the repeated work not repeat, and the first pass use every core.

WHY NOT THREADS. `ast.parse` and `tokenize` are CPU-bound and hold the GIL, so
a thread pool over 18,000 files runs at one core and adds contention. Processes
work, with one condition: nothing big may cross the boundary. Workers here take
a PATH and return small plain dicts. The web object -- 327 MB pickled for
ha_core -- never leaves the parent, which matters doubly on Windows, where
spawn re-imports the module for every worker instead of forking.

WHY CACHING MATTERS MORE. The pipeline pauses for a model and is re-run to
continue, so `linker.build` and `prose.build` were being paid on every resume.
A disk cache makes the second run free, which beats any speed-up of work that
did not need doing.

FINGERPRINT. Cheap and honest: file count plus the newest mtime plus total
bytes. Editing a file changes its mtime and busts the cache; touching nothing
reuses it. It cannot detect an edit that preserves both mtime and size, which
is a trade taken deliberately over hashing 18,000 files on every run.
"""
from __future__ import annotations

import hashlib
import os
import pickle
import time

SKIP = {".git", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache",
        "node_modules", ".tox", "build", "dist"}


def py_files(root):
    out = []
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if d not in SKIP]
        for f in fn:
            if f.endswith(".py"):
                out.append(os.path.join(dp, f))
    out.sort()
    return out


def fingerprint(root, extra=""):
    files = py_files(root)
    n = len(files)
    newest = 0.0
    total = 0
    for p in files:
        try:
            st = os.stat(p)
        except OSError:
            continue
        total += st.st_size
        if st.st_mtime > newest:
            newest = st.st_mtime
    h = hashlib.sha1(f"{root}|{n}|{newest:.0f}|{total}|{extra}".encode()).hexdigest()
    return h[:16], n


def cached(tag, root, build, extra="", cache_dir=".fastcache", verbose=True):
    """Run `build()` once per corpus state; reuse the pickle afterwards."""
    os.makedirs(cache_dir, exist_ok=True)
    fp, n = fingerprint(root, extra)
    path = os.path.join(cache_dir, f"{tag}-{fp}.pkl")
    if os.path.isfile(path):
        try:
            with open(path, "rb") as f:
                v = pickle.load(f)
            if verbose:
                print(f"  {tag}: cached ({n:,} files)", flush=True)
            return v
        except Exception:                                      # noqa: BLE001
            pass
    t0 = time.time()
    v = build()
    try:
        with open(path, "wb") as f:
            pickle.dump(v, f, 4)
    except Exception:                                          # noqa: BLE001
        pass
    if verbose:
        print(f"  {tag}: built {n:,} files in {time.time()-t0:.0f}s", flush=True)
    return v


def pmap(fn, items, workers=None, chunk=200, verbose=True, label=""):
    """Map over files with processes, falling back to serial on any failure.

    A pool that cannot start is not worth an exception -- the serial path is
    slower, not wrong.
    """
    if workers is None:
        workers = max(1, (os.cpu_count() or 2) - 1)
    if workers <= 1 or len(items) < chunk:
        return [fn(x) for x in items]
    try:
        from concurrent.futures import ProcessPoolExecutor
        out = []
        t0 = time.time()
        with ProcessPoolExecutor(max_workers=workers) as ex:
            for i, r in enumerate(ex.map(fn, items, chunksize=max(1, len(items) // (workers * 8)))):
                out.append(r)
                if verbose and label and i and i % 4000 == 0:
                    print(f"    {label}: {i:,}/{len(items):,} "
                          f"({time.time()-t0:.0f}s)", flush=True)
        return out
    except Exception as e:                                     # noqa: BLE001
        if verbose:
            print(f"    pool unavailable ({e.__class__.__name__}), running serial",
                  flush=True)
        return [fn(x) for x in items]
