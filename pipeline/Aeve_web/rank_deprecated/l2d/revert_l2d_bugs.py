"""revert_l2d_bugs -- put D:/L2D back exactly as it was.

D:/L2D HAS NO `.git`. That is the whole reason this file exists: there is no
`git checkout` to fall back on, so the only way the 20 injected bugs are
reversible is if the original line of every edit was recorded before it was
touched. `revert.json` holds them, plus a SHA-256 of each file both before and
after injection.

    python revert_l2d_bugs.py --check     # report only, change nothing
    python revert_l2d_bugs.py             # restore
    python revert_l2d_bugs.py --force     # restore even if a file has drifted

THE HASH GUARD IS NOT CEREMONY. If you edited one of these 14 files after the
injection, blindly writing the recorded original back would silently destroy
that edit. So a file whose hash matches neither the bugged nor the original
state is REFUSED by default and reported, and you decide.

A file already matching `sha_original` is left alone and counted as
already-reverted, so running this twice is safe.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", default="D:/L2D")
    ap.add_argument("--map", default=os.path.join(HERE, "revert.json"))
    ap.add_argument("--check", action="store_true", help="report only")
    ap.add_argument("--force", action="store_true",
                    help="restore even where the file has drifted since injection")
    a = ap.parse_args()

    plan = json.load(open(a.map, encoding="utf-8"))
    done = skipped = drifted = missing = 0

    for entry in plan:
        path = os.path.join(a.root, entry["file"].replace("/", os.sep))
        if not os.path.isfile(path):
            print(f"  MISSING   {entry['file']}")
            missing += 1
            continue
        raw = open(path, "rb").read()
        h = sha(raw)
        if h == entry["sha_original"]:
            print(f"  already   {entry['file']}")
            skipped += 1
            continue
        if h != entry["sha_bugged"] and not a.force:
            print(f"  DRIFTED   {entry['file']}  -- edited since injection, "
                  f"NOT touched. Use --force to overwrite it anyway.")
            drifted += 1
            continue

        lines = raw.split(b"\n")
        ok = True
        for e in entry["edits"]:
            i = e["line"] - 1
            cur = lines[i]
            eol = b"\r" if cur.endswith(b"\r") else b""
            body = (cur[:-1] if eol else cur).decode("utf-8", "replace")
            if body != e["bugged"] and body != e["original"]:
                print(f"  LINE MOVED  {entry['file']}:{e['line']} -- expected the "
                      f"injected line, found something else. Not touching this file.")
                ok = False
                break
            lines[i] = e["original"].encode("utf-8") + eol
        if not ok:
            drifted += 1
            continue
        new = b"\n".join(lines)
        if a.check:
            print(f"  would fix {entry['file']}  "
                  f"({len(entry['edits'])} line(s))")
            done += 1
            continue
        open(path, "wb").write(new)
        got = sha(new)
        mark = "ok" if got == entry["sha_original"] else "HASH MISMATCH"
        print(f"  restored  {entry['file']}  ({len(entry['edits'])} line(s))  {mark}")
        done += 1

    print(f"\n  {'would restore' if a.check else 'restored'} {done}, "
          f"already clean {skipped}, drifted {drifted}, missing {missing}")
    if drifted:
        print("  A DRIFTED file was left exactly as it is. Look at it before "
              "using --force;\n  the recorded original is in revert.json under "
              "that file's `edits`.")
    return 1 if (drifted or missing) else 0


if __name__ == "__main__":
    sys.exit(main())
