"""mirror_repo — copy a repo's Python files to a scratch tree.

WHY

`plant_bugs --revert` restores by running `git checkout`, so on a corpus that
is not a git working tree the fifty planted edits are permanent. The manifest
cannot stand in for git either: it records `before.strip()[:120]`, which has
lost the line's indentation and truncates anything longer, so restoring from
it would silently corrupt the file it was meant to repair.

Rather than make the user turn a source tree into a git repo to run an
experiment, plant into a COPY. The original is opened for reading and never
written. Deleting the mirror afterwards is the whole cleanup.

Only `.py` files are copied: the token web reads nothing else, and skipping
the rest keeps the mirror small and the copy quick.

    python mirror_repo.py D:\\ansible-devel D:\\_holdout_corpus
    python mirror_repo.py --clean D:\\_holdout_corpus
"""
import os
import shutil
import sys

SKIP_DIRS = {".git", ".hg", ".svn", "__pycache__", ".tox", ".venv", "venv",
             "node_modules", ".mypy_cache", ".pytest_cache", ".idea", ".vscode"}


def mirror(src, dst):
    src = os.path.abspath(src)
    dst = os.path.abspath(dst)
    if os.path.commonpath([src, dst]) == src:
        print(f"!! destination {dst} is inside the source; refusing")
        return 1
    if not os.path.isdir(src):
        print(f"!! source {src} does not exist")
        return 1
    if os.path.exists(dst):
        print(f"  removing previous mirror {dst}")
        shutil.rmtree(dst, ignore_errors=True)
    n = 0
    total = 0
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            if not f.endswith(".py"):
                continue
            s = os.path.join(root, f)
            rel = os.path.relpath(s, src)
            d = os.path.join(dst, rel)
            os.makedirs(os.path.dirname(d), exist_ok=True)
            try:
                shutil.copyfile(s, d)
            except Exception as e:                            # noqa: BLE001
                print(f"  skipped {rel} ({e})")
                continue
            n += 1
            total += os.path.getsize(d)
    print(f"  mirrored {n} .py file(s), {total/1e6:.1f} MB -> {dst}")
    print(f"  the original at {src} was opened read-only and is untouched")
    return 0 if n else 1


def main():
    args = sys.argv[1:]
    if args and args[0] == "--clean":
        t = os.path.abspath(args[1])
        if os.path.isdir(t):
            shutil.rmtree(t, ignore_errors=True)
            print(f"  removed {t}")
        else:
            print(f"  nothing at {t}")
        return 0
    if len(args) != 2:
        print(__doc__)
        return 2
    return mirror(args[0], args[1])


if __name__ == "__main__":
    sys.exit(main())
