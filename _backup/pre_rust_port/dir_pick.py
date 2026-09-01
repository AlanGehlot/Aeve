"""dir_pick -- choose directories from the SYMPTOM and the PATHS. Nothing else.

WHAT THIS IS STANDING IN FOR

The plan is to hand an API model the directories a candidate pool lives in and
let it say which could hold the bug. Before wiring a model in, the rest of the
pipeline has to be measurable -- and it cannot be measured with a single global
`--dirs`, because one directory list is wrong for nineteen of twenty cases.

So this writes the answer a model would write: one list per case. It is
deliberately dumb -- word overlap between the report and the path -- because a
dumb path-only chooser is the FLOOR. If the pipeline improves with this, a
model can only do better; if it does not improve with this, the idea is wrong
and no model will rescue it.

THE RULE IT PLAYS BY

  It reads the symptom string and the file PATHS. That is all.

No file is opened. No line, identifier, docstring or import is consulted, and
neither is the case's `file`/`qname`/`line` -- those exist only for `--score`,
after the answer is fixed. A chooser that has seen the code proves nothing
about a model that has seen only a listing, and this project has already been
burnt once by a lexicon that quietly contained the eval's vocabulary.

WHY IT KEEPS SO MANY

`--dirs` is a GATE: a directory that is not listed cannot be recovered by any
amount of ranking downstream, and presence is the one property worth more than
rank here. So `keep` defaults high and every directory with ANY overlap is
kept. Trimming it is an experiment to run, not a default to assume.

    python dir_pick.py <corpus> --cases cases-select.json --out logs/dirs.json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import c2e_web as W                                           # noqa: E402


def path_words(rel: str):
    """Every word in a path, split the same way identifiers are split."""
    rel = rel[:-3] if rel.endswith(".py") else rel
    out = set()
    for seg in rel.replace("\\", "/").split("/"):
        for piece in W.split_ident(seg):
            if len(piece) > 1:
                out.add(piece.lower())
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("root")
    ap.add_argument("--cases", required=True)
    ap.add_argument("--style", default="vague")
    ap.add_argument("--out", default="logs/dirs.json")
    ap.add_argument("--keep", type=int, default=40,
                    help="max directories per case (default 40, high on "
                         "purpose -- this is a gate)")
    ap.add_argument("--prefer", type=int, default=3,
                    help="how many top FILES to name as --prefer per case")
    a = ap.parse_args()

    import code2english as c2e
    files = c2e.walk_python(a.root, skip_tests=True)
    rels = [os.path.relpath(f, a.root).replace(os.sep, "/") for f in files]
    dwords, dfiles = {}, {}
    for rel in rels:
        d = os.path.dirname(rel)
        dwords.setdefault(d, set()).update(path_words(d))
        dfiles.setdefault(d, []).append(rel)

    cases = json.load(open(a.cases, encoding="utf-8"))
    if isinstance(cases, dict):
        cases = cases.get("cases", cases)

    out = {}
    for c in cases:
        sym = (c.get("symptoms", {}) or {}).get(a.style) or c.get("symptom") or ""
        if not sym:
            continue
        key = c.get("qname") or c.get("file")
        want = set()
        for w in re.findall(r"[A-Za-z][A-Za-z0-9_]+", sym):
            for piece in W.split_ident(w):
                if len(piece) > 2:
                    want.add(piece.lower())

        scored = []
        for d, ws in dwords.items():
            hit = want & ws
            if hit:
                # Deeper directories are more specific: `components/snmp`
                # says more than `components`. Depth breaks ties only.
                scored.append((len(hit), d.count("/"), d))
        scored.sort(reverse=True)
        dirs = [d for _h, _dep, d in scored[:a.keep]]

        pref = []
        for d in dirs[:4]:
            for rel in dfiles.get(d, []):
                base = os.path.basename(rel)
                if want & path_words(base):
                    pref.append(base)
        out[key] = {"dirs": dirs, "prefer": sorted(set(pref))[:a.prefer]}
        print(f"  {str(key)[:40]:42s} {len(dirs):4d} dirs  "
              f"prefer={out[key]['prefer']}")

    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    json.dump(out, open(a.out, "w", encoding="utf-8"), indent=1)
    empty = sum(1 for v in out.values() if not v["dirs"])
    print(f"\n  wrote {a.out}  ({len(out)} cases, {empty} with NO directory)")
    if empty:
        print("  A case with no directory is gated to nothing and will score "
              "0. That is the chooser failing, not the localiser.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
