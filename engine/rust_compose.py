"""Run `compose`'s line scan in Rust, or say why it could not.

WHAT THIS REPLACES. `Web.compose` walks every line of the corpus, scores it
against the landed tokens, and computes `oddity` from three context tables.
That scan is the whole cost: measured on 344 files / 125,719 lines, Python
takes 1.9-3.3 s per query depending on how many tokens landed, and the Rust
scorer over the same index takes 0.09-0.16 s -- 18-23x, with every returned
row identical to the last bit.

The scan is ALL this replaces. Expansion, landing, scoping and the linkers
stay in Python: they are O(query), not O(codebase), and they are where the
design work lives.

FALLING BACK IS NORMAL, AND IT SAYS SO. No binary, no index, a corpus that
has changed since the index was built, a flag the crate does not implement --
every one of those returns None and the caller runs the Python. What must
never happen is a silent fallback that looks like a Rust run, so `why` on the
returned object records which path was taken and the caller prints it.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import time

try:
    import rust_paths
except ImportError:                                  # engine not on sys.path
    rust_paths = None


class Result:
    """Rows plus how they were produced."""

    __slots__ = ("rows", "path", "why", "seconds")

    def __init__(self, rows, path, why, seconds):
        self.rows, self.path, self.why, self.seconds = rows, path, why, seconds


def _exe():
    return rust_paths.crate_bin("c2e_index") if rust_paths else None


def index_path(root: str) -> str:
    """Where this corpus's index lives -- OUTSIDE the corpus.

    IT USED TO BE `<root>/.aeve/web.bin`, AND THAT WAS WRONG. An index is a
    cache OF a corpus, not part of one, and putting it inside the tree being
    searched did real damage:

      * `git worktree remove` left the directory behind, because `.aeve` was
        still in it;
      * the leftover directory then looked populated, so the eval harness's
        `if not os.path.exists(wt_path)` skipped re-creating the worktree;
      * every later run of that case searched a tree containing nothing but
        `.aeve`, indexed 0 files, and returned an empty pool.

    Fifty-seven worktrees were in that state. Keyed by the absolute root so
    two corpora cannot collide, and `AEVE_CACHE` moves the whole cache.
    """
    base = os.environ.get("AEVE_CACHE") or os.path.join(
        os.path.expanduser("~"), ".aeve", "index")
    os.makedirs(base, exist_ok=True)
    a = os.path.abspath(root)
    key = hashlib.sha1(a.encode("utf-8", "replace")).hexdigest()[:16]
    stem = "".join(c if c.isalnum() or c in "-_" else "_"
                   for c in os.path.basename(a))[:48] or "corpus"
    return os.path.join(base, f"{stem}-{key}.bin")


def index_file_count(path: str):
    """How many files the index says it holds, or None if it is not one.

    Read straight from the header: magic, then `N_SECTIONS` u64 offsets, then
    n_files. Cheap enough to do on every query.
    """
    import struct
    try:
        with open(path, "rb") as fh:
            head = fh.read(8 + 21 * 8 + 8)
    except OSError:
        return None
    if len(head) < 8 + 21 * 8 + 8 or head[:8] != b"AEVEIDX1":
        return None
    return struct.unpack_from("<Q", head, 8 + 21 * 8)[0]


#: HOW MANY CORPUS INDEXES TO KEEP. `AEVE_CACHE_KEEP` overrides.
#:
#: The index is keyed by absolute root, and an eval harness gives every case
#: its own throwaway worktree -- so a 731-case run leaves 731 indexes that
#: will never be read again. On ansible-sized repos that is tens of GB, and
#: the failure mode is a disk that fills up halfway through a run. Keep the
#: most recent few and drop the rest; a dropped index costs one rebuild.
CACHE_KEEP = int(os.environ.get("AEVE_CACHE_KEEP", "6") or 6)


def prune_cache(keep: int = None, exclude: str = None) -> int:
    """Drop all but the `keep` most recently used indexes. Returns how many."""
    keep = CACHE_KEEP if keep is None else keep
    base = os.path.dirname(index_path(os.getcwd()))
    try:
        names = [os.path.join(base, f) for f in os.listdir(base)
                 if f.endswith(".bin")]
    except OSError:
        return 0
    if exclude:
        exclude = os.path.abspath(exclude)
        names = [n for n in names if os.path.abspath(n) != exclude]
    if len(names) <= keep:
        return 0
    try:
        names.sort(key=os.path.getmtime, reverse=True)
    except OSError:
        return 0
    dropped = 0
    for n in names[keep:]:
        try:
            os.remove(n)
            dropped += 1
        except OSError:
            pass
        #: SIDECARS GO WITH THEIR INDEX. `rust_web` caches `derive_bridge`
        #: next to the .bin as `<index>.bridge`; an index that is pruned and a
        #: sidecar that is not leaves a file keyed on an mtime nothing has any
        #: more, which never matches and is never collected.
        for suf in (".bridge",):
            try:
                os.remove(n + suf)
            except OSError:
                pass
    return dropped


def index_state(root: str, files):
    """-> (is_current, why_not). Is the index newer than every file it was
    built from, and does it hold the same number of them?

    A STALE OR PARTIAL INDEX IS THE ONE FAILURE THAT LOOKS LIKE SUCCESS -- it
    answers instantly and describes a repository that is not this one. An
    `emit.py` that cannot import `filesel` exits after writing an index of
    ZERO files, and an empty index returns no candidates in 3 ms, which reads
    as a very fast query rather than a broken one. So the count is checked,
    not just the timestamp.

    IT RETURNS A REASON BECAUSE "STALE" IS NOT A DIAGNOSIS. Two callers ask
    this question about the same corpus seconds apart -- `web_locator._web`
    with the file list it WALKED, and `_compose` with the file list the INDEX
    holds -- and they can disagree. When they do, "index missing or stale" is
    the only thing on screen and every one of the four ways to fail looks the
    same. Naming the file and the two timestamps is the difference between one
    more run and an afternoon.
    """
    p = index_path(root)
    if not os.path.isfile(p):
        return False, f"no index at {p}"
    n = index_file_count(p)
    if n != len(files):
        return False, (f"index holds {n:,} files, this corpus walked "
                       f"{len(files):,}")
    try:
        t = os.path.getmtime(p)
    except OSError as ex:
        return False, f"cannot stat the index: {ex}"
    for f in files:
        try:
            ft = os.path.getmtime(f)
        except OSError as ex:
            return False, f"cannot stat {f}: {ex}"
        if ft > t:
            return False, (f"{f} is {ft - t:.1f}s newer than the index "
                           f"(file {ft:.0f}, index {t:.0f})")
    return True, ""


def index_is_current(root: str, files) -> bool:
    """`index_state` without the reason, for callers that only branch on it."""
    return index_state(root, files)[0]


def build_index(root: str, verbose: bool = True) -> bool:
    """`emit.py | c2e_index build`. True if an index is now current."""
    exe = _exe()
    if not exe:
        return False
    crate = rust_paths.crate_dir("c2e_index")
    emit = os.path.join(crate, "emit.py") if crate else None
    if not emit or not os.path.isfile(emit):
        return False
    out = index_path(root)
    #: WRITE TO A TEMP AND REPLACE, and close our own maps first.
    #:
    #: Building straight onto `web.bin` fails on Windows the moment
    #: anything has it mapped -- `os error 1224` -- and a half-written
    #: index is worse than none. Temp + `os.replace` also means a
    #: crashed build leaves the previous index intact.
    try:
        import rust_web
        rust_web.close(out)
    except ImportError:
        pass
    tmp = out + '.tmp'
    env = dict(os.environ)
    #: `emit.py` imports BOTH `c2e_web` (beside this file) and `filesel`
    #: (in `pkgs/thinking`). It runs as a subprocess, so it does not inherit
    #: this process's `sys.path` -- only `PYTHONPATH`. Passing one of the two
    #: built an index of ZERO files that then answered every query with
    #: nothing, quickly.
    here = os.path.dirname(os.path.abspath(__file__))
    paths = [here, crate]
    try:
        import c2e_terms
        paths.append(os.path.dirname(c2e_terms._filesel().__file__))
    except Exception:                                       # noqa: BLE001
        pass
    if env.get("PYTHONPATH"):
        paths.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(paths)
    t0 = time.perf_counter()
    try:
        p1 = subprocess.Popen([sys.executable, emit, root], stdout=subprocess.PIPE,
                              env=env, cwd=crate)
        p2 = subprocess.Popen([exe, "build", tmp, "--cap", "40000"],
                              stdin=p1.stdout)
        p1.stdout.close()
        rc = p2.wait()
        p1.wait()
    except OSError:
        return False
    if rc == 0:
        #: Bound the cache here, where a new index has just been added.
        prune_cache(exclude=out)
    if rc != 0:
        try:
            os.remove(tmp)
        except OSError:
            pass
        if verbose:
            print('  rust index: FAILED', flush=True)
        return False
    try:
        os.replace(tmp, out)
    except OSError as ex:
        #: NAMED, not swallowed. On Windows this is what a
        #: still-mapped index looks like, and the caller has to know
        #: it is about to run on the OLD index, not a new one.
        if verbose:
            print('  rust index: built but could not replace '
                  + os.path.basename(out) + ' (' + str(ex)
                  + '); keeping the old one', flush=True)
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False
    if verbose:
        print(f'  rust index: built in '
              f'{time.perf_counter() - t0:.1f}s', flush=True)
    return True


def _odd_knobs():
    """`odd_reduce` / `odd_k` / `odd_nums`, as rig set them for this run.

    READ, NOT PASSED, because `rig` installs its `oddity` by replacing the
    method on the class -- there is no argument to intercept. If `rig` is not
    in the process, the unpatched `c2e_web` defaults are the right answer.
    """
    rig = sys.modules.get("rig")
    st = getattr(rig, "STATE", {}) if rig else {}
    return (st.get("odd_reduce", "sum"), st.get("odd_k"),
            st.get("odd_nums", 1))


#: THE LAST DECISION THIS MODULE MADE, so a caller can report which scan
#: ran without threading a return value up through `Web.compose` and
#: `rig`'s wrapper. A fallback nobody can see is a fallback nobody
#: fixes.
LAST = None


def compose(*a, **k):
    """`_compose`, remembering what it decided."""
    global LAST
    LAST = _compose(*a, **k)
    return LAST


def _compose(web, landed, only=None, n=900, min_hit=1, prefer=None,
             root=None, verbose=True):
    """`web.compose(...)` via `c2e_index query`, or None to use the Python.

    Returns a `Result` whose `.rows` are exactly `compose`'s
    `(sc, w, odd, why, fi, li, nh)` tuples, so the caller substitutes one for
    the other and changes nothing else.
    """
    t0 = time.perf_counter()
    root = root or getattr(web, "_root", None)
    if root is None:
        return Result(None, "python", "no corpus root on the web", 0.0)
    exe = _exe()
    if not exe:
        return Result(None, "python", "c2e_index not built", 0.0)

    #: NO `func_p` GUARD, because there is nothing to guard.
    #:
    #: The function-level pooling the pipeline actually uses is applied AFTER
    #: this scan, in `web_locator._collapse`, from `AEVE_WEB_FUNC_P` -- it
    #: divides each function's summed line score by `n_real ** p`. It never
    #: reaches `compose`. The guard here tested `web._func_p`, an attribute
    #: nothing sets, so it never fired; worse, it implied the crate was
    #: missing something it does not need.

    files = list(web.files)
    #: ASK ABOUT THE SAME FILES `_web` ASKED ABOUT. `web.files` are the paths
    #: the index HOLDS; `_walk_files` are the paths `_web` walked and checked
    #: before it mapped the thing. They should be the same corpus, and when
    #: they are not the walked list is the one whose verdict was acted on.
    _checked = getattr(web, "_walk_files", None) or files
    #: THIS FUNCTION NEVER BUILDS. There is exactly one builder --
    #: `web_locator._web` -- and it runs BEFORE anything maps the file.
    #:
    #: Building here as well is what produced the second build: `_web`
    #: built the index and mapped it, then the first query decided it
    #: was not current and rebuilt it underneath that mapping. On
    #: Windows that is `os error 1224` and every query falls back to
    #: Python; on Linux it silently swaps the file a live mmap is
    #: reading. Two builders, one file, no owner.
    ok, why = index_state(root, _checked)
    if not ok:
        return Result(None, "python",
                      f"index not usable ({why}) -- only _web rebuilds", 0.0)

    reduce_, k, nums = _odd_knobs()
    args = [exe, "query", index_path(root), "--keep", str(min(n, 10 ** 6)),
            "--min-hit", str(min_hit), "--odd-reduce", reduce_,
            "--odd-nums", "1" if nums else "0"]
    if k is not None:
        args += ["--odd-k", repr(float(k))]

    tmp = os.path.join(os.path.dirname(index_path(root)), "_q")
    if only is not None:
        with open(tmp + ".only", "w", encoding="utf-8") as fh:
            fh.write("\n".join(files[fi] for fi in only))
        args += ["--only", tmp + ".only"]
    if prefer:
        with open(tmp + ".prefer", "w", encoding="utf-8") as fh:
            fh.write("\n".join(f"{files[fi]}\t{m!r}" for fi, m in prefer.items()))
        args += ["--prefer", tmp + ".prefer"]

    stdin = "".join(f"{t}\t{w!r}\n" for t, w in landed.items())
    try:
        p = subprocess.run(args, input=stdin, capture_output=True, text=True)
    except OSError as ex:
        return Result(None, "python", f"could not run c2e_index ({ex})", 0.0)
    if p.returncode != 0:
        first = (p.stderr or "").strip().splitlines()
        return Result(None, "python",
                      f"c2e_index exit {p.returncode}: "
                      f"{first[0] if first else 'no message'}", 0.0)

    #: WHEN THE WEB *IS* THE INDEX, THE INDEX'S NUMBERING IS THE WEB'S.
    #:
    #: This remapped the crate's file id back through the PATH -- written for
    #: a Python `Web` built from its own walk, whose numbering really can
    #: differ from the index's. A `RustWeb` has no separate numbering: its
    #: `files` list is literally `[ix.files[i] ...]`, the same table the crate
    #: printed from. Remapping it through a string was work that could only
    #: introduce a disagreement, and it did -- one path that failed to match
    #: aborted the whole scan and sent a 90,189-line corpus to the Python
    #: scanner, reporting nothing but the first offending name.
    #:
    #: So: index-backed web -> trust the id. Anything else -> remap by path,
    #: and if THAT fails, say how badly rather than dying on the first one.
    by_id = getattr(web, "_index_path", None) is not None
    byname = {} if by_id else {f.replace("\\", "/"): i
                               for i, f in enumerate(files)}
    rows = []
    misses = []
    for line in p.stdout.splitlines():
        if not line or line[0] == "#":
            continue
        f = line.split("\t")
        if by_id:
            fi = int(f[1])
            if fi >= len(files):
                return Result(None, "python",
                              f"index returned file id {fi} but the web holds "
                              f"only {len(files):,} files -- the index and the "
                              f"mapping disagree", 0.0)
        else:
            fi = byname.get(f[7].replace("\\", "/"))
            if fi is None:
                if len(misses) < 3:
                    misses.append(f[7])
                continue
        rows.append((float(f[3]), float(f[4]), float(f[5]), "",
                     fi, int(f[2]), int(f[6])))
    if misses:
        #: A FEW UNMATCHED PATHS ARE A BUG; ALL OF THEM ARE A DIFFERENT CORPUS.
        #: Losing a handful of lines silently is worse than saying so, and
        #: throwing away a whole correct scan over one of them is worse still.
        return Result(None, "python",
                      f"{len(misses)}+ paths the crate returned are not in the "
                      f"web's {len(files):,} files, e.g. {misses[0]!r}; the "
                      f"web's first is {files[0]!r}", 0.0)
    return Result(rows, "rust", "", time.perf_counter() - t0)
