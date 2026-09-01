"""
One safe way to replace a file's contents.

Every write path in Aeve (line_journal, patch_tool, write_file) used the same
mkstemp + os.replace recipe, and all three shared the same three defects:

* **Permissions were destroyed** (E-M1). mkstemp creates 0600 files, so every
  edited file came out owner-only: a 755 script lost its +x, a group-readable
  config became private. Now the original mode (and owner, where the OS allows)
  is copied onto the replacement before the swap.
* **Symlinks were replaced by regular files** (E-M2). os.replace onto a symlink
  path swaps out the LINK, leaving the real target untouched and the "edited"
  file a plain copy. Writes now resolve the link and replace the target.
* **No fsync** (E-M3). os.replace is atomic against crashes of the *rename*,
  but the data being renamed could still be sitting in the page cache; a power
  cut could land an empty file. The temp file is fsynced before the swap.

The Windows retry loop (antivirus / indexers briefly holding the destination)
comes from patch_tool, where it was learned the hard way.
"""
from __future__ import annotations

import os
import tempfile
import time

#: process umask, sampled once (os.umask can only be read by writing it)
_UMASK = None


def _umask() -> int:
    global _UMASK
    if _UMASK is None:
        try:
            cur = os.umask(0o022)
            os.umask(cur)
            _UMASK = cur
        except OSError:
            _UMASK = 0o022
    return _UMASK


def _replace_with_retry(src: str, dst: str) -> None:
    """os.replace with exponential backoff for transient Windows locks."""
    for attempt in range(10):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            time.sleep(0.05 * (2 ** attempt))
    os.replace(src, dst)      # final attempt: let the real error surface


def replace_file_content(path: str, content: str, encoding: str = "utf-8") -> str:
    """
    Atomically replace `path` with `content`, preserving identity.

    Follows a symlinked `path` to its real target; preserves mode (and uid/gid
    where supported) of an existing file; gives a NEW file a normal 0666&~umask
    mode instead of mkstemp's 0600; fsyncs before the atomic swap.

    Returns the real path that was written.
    """
    real = os.path.realpath(path)
    parent = os.path.dirname(os.path.abspath(real)) or "."
    os.makedirs(parent, exist_ok=True)

    st = None
    try:
        st = os.stat(real)
    except OSError:
        pass                      # new file

    fd, tmp = tempfile.mkstemp(dir=parent, prefix=".aeve_write_")
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        if st is not None:
            try:
                os.chmod(tmp, st.st_mode & 0o7777)
            except OSError:
                pass
            if hasattr(os, "chown"):
                try:
                    os.chown(tmp, st.st_uid, st.st_gid)
                except OSError:
                    pass          # not owner / not permitted: keep going
        else:
            try:
                os.chmod(tmp, 0o666 & ~_umask())
            except OSError:
                pass
        _replace_with_retry(tmp, real)
        tmp = None
        return real
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def replace_file_lines(path: str, lines, encoding: str = "utf-8") -> str:
    """replace_file_content for a list of lines that already carry endings."""
    return replace_file_content(path, "".join(lines), encoding=encoding)
