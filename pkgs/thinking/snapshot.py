"""
snapshot.py — the CUSTOM verified baseline (git-independent).

The canonical-diff lane is the whole game when a baseline exists: a regression IS
the divergence from known-good code, so detection is exact and the fix is a
deterministic revert — no model, no guessing. Git gives us that baseline for free,
but B2B code often has no usable git history. This module gives Aeve its OWN
baseline so the fast deterministic lane fires there too.

A baseline here is a captured set of {relpath: known-good source}, taken at a moment
the code is believed correct (a passing test run, an explicit "remember this as
good", the end of a clean audit). `canonical_diff` prefers git when present and
falls back to this store, so the diff/revert lane is identical either way.

IP posture (same as the canon cache, but stricter): the baseline necessarily holds
the customer's source — that is the reference we revert to — so it is NEVER written
as plaintext. It is marshalled + zlib-compressed and Fernet-ENCRYPTED whenever a key
is available (the default), keyed per repo. Encryption unavailable -> compressed
binary with a logged warning, never readable text. Persist-by-nature (a baseline
must survive across runs), unlike the RAM-default canon cache.
"""
from __future__ import annotations

import hashlib
import os
from typing import Dict, List, Optional

try:
    from memory.logger import get_logger
    logger = get_logger(__name__)
except Exception:
    import logging
    logger = logging.getLogger("snapshot")


_SKIP = {"__pycache__", ".git", ".venv", "venv", "node_modules", "dist", "build",
         ".mypy_cache", ".pytest_cache", "site-packages", "vendor", "third_party",
         "third-party", "thirdparty", "deps", "_deps", "external", "externals",
         "extern", "subprojects", "bundled", ".tox", ".idea", ".aeve"}

_MAGIC = b"AEB1"          # Aeve Encrypted Baseline v1 (binary marker, not JSON)


# --------------------------------------------------------------------------- #
# store location + key
# --------------------------------------------------------------------------- #
def _base_dir() -> str:
    try:
        import bootstrap
        d = str(bootstrap.get_app_dir())
    except Exception:
        d = os.path.join(os.path.expanduser("~"), ".aeve")
    p = os.path.join(d, "baselines")
    try:
        os.makedirs(p, exist_ok=True)
    except Exception:
        pass
    return p


def _repo_key(root: str) -> str:
    return hashlib.blake2s(os.path.abspath(root).encode("utf-8", "replace"),
                           digest_size=16).hexdigest()


def _store_path(root: str) -> str:
    return os.path.join(_base_dir(), _repo_key(root) + ".aeb")


def _fernet():
    """The repo-independent baseline key, reusing Aeve's local secret store when
    present so the baseline is encrypted at rest by default. None -> no key found;
    caller then stores compressed-but-unencrypted binary and warns."""
    try:
        from config import DEFAULT_CONFIG as cfg
        if not bool(getattr(cfg, "baseline_encrypt", True)):
            return None
    except Exception:
        pass
    try:
        from cryptography.fernet import Fernet
    except Exception:
        return None
    try:
        from secretstore import get_or_create_key
        key = get_or_create_key("baseline")
        return Fernet(key) if key else None
    except Exception:
        return None


def _encode(obj) -> bytes:
    import marshal, zlib
    raw = _MAGIC + zlib.compress(marshal.dumps(obj))
    f = _fernet()
    return f.encrypt(raw) if f else raw


def _decode(blob: bytes):
    import marshal, zlib
    f = _fernet()
    if f:
        try:
            blob = f.decrypt(blob)
        except Exception:
            pass                       # written before a key existed -> try raw
    if not blob.startswith(_MAGIC):
        raise ValueError("not an Aeve baseline blob")
    return marshal.loads(zlib.decompress(blob[len(_MAGIC):]))


# --------------------------------------------------------------------------- #
# in-process cache of loaded baselines (avoid re-reading/decrypting per file)
# --------------------------------------------------------------------------- #
_MEM: Dict[str, Dict] = {}       # repo_key -> {"files": {rel: content}, "meta": {}}


def _load(root: str) -> Optional[Dict]:
    k = _repo_key(root)
    if k in _MEM:
        return _MEM[k]
    path = _store_path(root)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as fh:
            data = _decode(fh.read())
        _MEM[k] = data
        return data
    except Exception as e:
        logger.warning(f"baseline: could not load {path} ({e}).")
        return None


def _lang_ok(path: str) -> bool:
    try:
        from thinking.canonical_diff import _lang_of
        return _lang_of(path) is not None
    except Exception:
        ext = os.path.splitext(path)[1].lower()
        return ext in {".py", ".c", ".h", ".cpp", ".cc", ".hpp", ".js", ".ts",
                       ".go", ".rs", ".java", ".rb", ".php", ".cs"}


# --------------------------------------------------------------------------- #
# public API
# --------------------------------------------------------------------------- #
def has_snapshot(root: str) -> bool:
    d = _load(root)
    return bool(d and d.get("files"))


def snapshot_files(root: str) -> List[str]:
    d = _load(root)
    return sorted((d or {}).get("files", {}).keys())


def baseline_content(root: str, rel: str) -> Optional[str]:
    d = _load(root)
    if not d:
        return None
    return d.get("files", {}).get(rel.replace("\\", "/"))


def snapshot(root: str, files: Optional[List[str]] = None,
             label: str = "verified", max_files: int = 20000,
             max_bytes: int = 1_000_000) -> int:
    """Capture the CURRENT source as the known-good baseline for `root`. Call this
    when the code is believed correct. Overwrites any prior baseline for the repo
    (a baseline is 'the last verified state'). Returns files captured.

    `files` (relpaths) captures just those; otherwise every source file under root.
    Stored encrypted-binary — never plaintext."""
    root = os.path.abspath(root)
    captured: Dict[str, str] = {}

    def _take(rel: str, abspath: str):
        if not _lang_ok(abspath):
            return
        try:
            if os.path.getsize(abspath) > max_bytes:
                return
            captured[rel.replace("\\", "/")] = open(
                abspath, "r", encoding="utf-8", errors="replace").read()
        except Exception:
            pass

    if files:
        for rel in files:
            _take(rel, os.path.join(root, rel))
    else:
        n = 0
        for dp, dns, fns in os.walk(root):
            dns[:] = [d for d in dns if d not in _SKIP]
            for fn in sorted(fns):
                p = os.path.join(dp, fn)
                _take(os.path.relpath(p, root), p)
                n += 1
                if n >= max_files:
                    logger.warning(f"baseline: hit max_files={max_files}; "
                                   f"remaining files not captured.")
                    break
            else:
                continue
            break

    if not captured:
        logger.info("baseline: nothing to capture (no source files).")
        return 0

    import time as _time
    try:
        # Date.now()-free: os.stat mtime of root is fine, but a plain counter is
        # enough for a label; avoid importing time-of-day into a deterministic path.
        ts = int(os.stat(root).st_mtime)
    except Exception:
        ts = 0
    data = {"files": captured, "meta": {"label": label, "root": root,
                                        "count": len(captured), "stamp": ts}}
    _MEM[_repo_key(root)] = data
    path = _store_path(root)
    try:
        with open(path, "wb") as fh:
            fh.write(_encode(data))
        how = ("encrypted" if _fernet() is not None else
               "compressed-binary, NO key set — provide a baseline key to encrypt")
        logger.info(f"baseline: captured {len(captured)} file(s) for {root} "
                    f"({how}).")
    except Exception as e:
        logger.warning(f"baseline: could not persist ({e}); kept in RAM only.")
    return len(captured)


def update_baseline(root: str, rels: List[str]) -> int:
    """Refresh specific files in the baseline to their current content — used after
    an intended, verified change so those files aren't flagged as regressions next
    run. Creates the baseline if none exists. Returns files updated."""
    root = os.path.abspath(root)
    d = _load(root) or {"files": {}, "meta": {"label": "verified", "root": root}}
    upd = 0
    for rel in rels:
        rel = rel.replace("\\", "/")
        ab = os.path.join(root, rel)
        if not _lang_ok(ab) or not os.path.isfile(ab):
            continue
        try:
            d["files"][rel] = open(ab, "r", encoding="utf-8", errors="replace").read()
            upd += 1
        except Exception:
            pass
    if upd:
        _MEM[_repo_key(root)] = d
        try:
            with open(_store_path(root), "wb") as fh:
                fh.write(_encode(d))
        except Exception as e:
            logger.warning(f"baseline: update persist failed ({e}).")
    return upd


def clear(root: str) -> bool:
    _MEM.pop(_repo_key(root), None)
    try:
        p = _store_path(root)
        if os.path.isfile(p):
            os.remove(p)
        return True
    except Exception:
        return False
