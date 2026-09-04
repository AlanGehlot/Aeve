"""Rebuild the gold key (file + line per bug) from the injector, on THIS disk.

The line numbers in `key_lines.json` were computed against one checkout. Run
this against your own tree so they are real for you.

    python regen_key.py D:\\L2D

WHAT IT WRITES
    key.json        [{"bug": 1, "file": "fix_grammars.py"}, ...]
    key_lines.json  {"1": {"file": ..., "lines": [9]}, ...}

WHY `lines` IS A LIST. The injector replaced STRINGS, not lines, and 6 of the 20
replacement strings are not unique in their file (bugs 2, 6, 7, 9, 19, 20). For
those the true line is one of several and nothing on disk says which. Scoring
counts a hit within +-1 of ANY of them, which is GENEROUS to the pipeline --
say so whenever you quote a line number.
"""
import json, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
root = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("L2D_REPO", r"D:\L2D")

src = open(os.path.join(HERE, "inject_bugs.py"), encoding="utf-8").read()
m = re.search(r"BUGS = \[(.*?)\n\]", src, re.S)
BUGS = eval("[" + m.group(1) + "]")                          # noqa: S307

key, lines, missing = [], {}, []
for b in BUGS:
    p = os.path.join(root, b["file"])
    key.append({"bug": b["id"], "file": b["file"]})
    if not os.path.isfile(p):
        missing.append(b["file"])
        continue
    text = open(p, encoding="utf-8", errors="replace").read().splitlines()
    hits = [n + 1 for n, ln in enumerate(text) if b["replace"] in ln]
    lines[str(b["id"])] = {"file": b["file"], "lines": hits}
    if not hits:
        print(f"  !! bug {b['id']:>2} {b['file']}: replacement string NOT FOUND -- "
              f"is the bug actually injected?")
    elif len(hits) > 1:
        print(f"     bug {b['id']:>2} {b['file']}: ambiguous, {len(hits)} matches {hits}")

json.dump(key, open(os.path.join(HERE, "key.json"), "w"), indent=1)
json.dump(lines, open(os.path.join(HERE, "key_lines.json"), "w"), indent=1)
print(f"\nwrote key.json ({len(key)} bugs) and key_lines.json "
      f"({sum(1 for v in lines.values() if v['lines'])} located)")
if missing:
    print("MISSING FILES:", missing)
