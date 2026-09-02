"""Pack ha_core's Python source into one stageable tarball.

The container needs the real source, not just the web cache: `func_of` reads
files from disk to attribute lines to functions, and `linker.py` / `prose.py`
parse them. The device shell is down, so this runs on your machine.

Run:   python pack_ha_core.py
Then tell Claude the output path.
"""
import os
import tarfile
import time

SRC = r"D:\ha_core"
DST = r"D:\Aeve\ha_core_py.tar.gz"
SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", ".mypy_cache",
             ".pytest_cache", "node_modules", ".tox", "build", "dist"}
KEEP_EXT = (".py",)

def main():
    if not os.path.isdir(SRC):
        raise SystemExit(f"not found: {SRC}")
    t0 = time.time()
    n = 0
    raw = 0
    with tarfile.open(DST, "w:gz", compresslevel=6) as tar:
        for dp, dn, fn in os.walk(SRC):
            dn[:] = [d for d in dn if d not in SKIP_DIRS]
            for f in fn:
                if not f.endswith(KEEP_EXT):
                    continue
                p = os.path.join(dp, f)
                try:
                    raw += os.path.getsize(p)
                    #: Store paths RELATIVE to the repo root, so the container
                    #: can unpack to any directory and the case files' paths
                    #: (`homeassistant/components/...`) still line up.
                    tar.add(p, arcname=os.path.relpath(p, SRC).replace(os.sep, "/"))
                    n += 1
                except OSError:
                    pass
                if n % 2000 == 0:
                    print(f"  {n:,} files, {raw/1e6:.0f} MB raw, "
                          f"{time.time()-t0:.0f}s", flush=True)
    mb = os.path.getsize(DST) / 1e6
    print(f"\nwrote {n:,} .py files, {raw/1e6:.0f} MB raw -> {DST} "
          f"({mb:.0f} MB, {time.time()-t0:.0f}s)")

    #: VERIFY. The first attempt produced a 6 MB archive that unpacked to
    #: 6,162 of 18,468 files and died with "Unexpected EOF" -- a truncation
    #: that looked like success until it was opened on the other side. Read it
    #: back and count; a bad archive should fail HERE, not twenty minutes later.
    print("verifying...")
    try:
        with tarfile.open(DST, "r:gz") as tar:
            m = sum(1 for x in tar if x.isfile())
    except Exception as e:                                     # noqa: BLE001
        raise SystemExit(f"ARCHIVE IS BROKEN ({e.__class__.__name__}: {e}).\n"
                         f"Delete {DST} and run again -- do not send it.")
    if m != n:
        raise SystemExit(f"ARCHIVE IS SHORT: wrote {n:,}, reads back {m:,}.\n"
                         f"Delete {DST} and run again -- do not send it.")
    print(f"OK: {m:,} files verified, {mb:.0f} MB. Ready to send.")
    if mb > 400:
        print("OVER 400 MB -- tell Claude and it will send a splitter.")

if __name__ == "__main__":
    main()
