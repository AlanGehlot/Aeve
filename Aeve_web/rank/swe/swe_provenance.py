"""swe_provenance -- prove the prompts contained nothing but names and reports.

    python swe_provenance.py --dir swe --repos D:/Aeve/swe_repos --prompts swe/prompts

THE CLAIM BEING CHECKED

Everything handed to the model was supposed to be exactly two things: the
DIRECTORY NAMES of the repository (with a file count), and the issue text the
reporter wrote. No file contents, no `cases.json`, no gold patch. If a single
line of source code leaked into a prompt, every number downstream is a
measurement of a model that had seen the answer.

Saying so is not evidence, so this checks it: every line of every prompt file
must be accounted for by one of

    1  the fixed instruction header,
    2  a directory that really exists in that repository,
    3  text that appears verbatim in that case's `problem_statement`.

Anything left over is printed. Rule 3 is the interesting one: a SWE issue very
often CONTAINS code -- a traceback, a snippet, a repr -- and that is fine and
must be allowed, because the reporter typed it into the issue. What must never
appear is code that is NOT in the report, because the only other place it could
have come from is the repository.

IT ALSO CHECKS THE OUTPUTS. `dirs.json` may only name directories that exist,
and `terms.json` may only contain words derivable from the report or from a
path -- a term that appears in NEITHER is a term that came from somewhere it
should not have.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import re
import sys
import warnings

warnings.filterwarnings("ignore", category=SyntaxWarning)

HERE = os.path.dirname(os.path.abspath(__file__))
_up = HERE
for _ in range(4):
    if _up not in sys.path:
        sys.path.insert(0, _up)
    _up = os.path.dirname(_up)

import swe_terms_dirs as TD                                    # noqa: E402
import swe_dir_prompts as DP                                   # noqa: E402

WORD = re.compile(r"[A-Za-z][A-Za-z0-9_]{1,}")


def norm(s):
    return " ".join(s.split())


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dir", required=True)
    ap.add_argument("--repos", required=True)
    ap.add_argument("--prompts", default="")
    a = ap.parse_args()

    d = a.dir
    cases = json.load(open(os.path.join(d, "cases.json"), encoding="utf-8"))
    syms = json.load(open(os.path.join(d, "symptoms.json"), encoding="utf-8"))
    text_of = [s.get("symptom", "") if isinstance(s, dict) else str(s)
               for s in syms]

    listing = {}
    for c in cases:
        proj = c["project"]
        if proj not in listing:
            root = os.path.join(a.repos, proj.replace("/", "__"))
            rels = TD.repo_paths(root)
            listing[proj] = (rels, {os.path.dirname(r) for r in rels} - {""})

    head_lines = {norm(l) for l in DP.HEAD.split("\n") if norm(l)}
    bad = collections.Counter()
    leaks = []

    # ---- 1. THE PROMPTS ---------------------------------------------------- #
    pdir = a.prompts or os.path.join(d, "prompts")
    n_files = n_lines = 0
    if os.path.isdir(pdir):
        by_proj = collections.defaultdict(list)
        for i, c in enumerate(cases):
            by_proj[c["project"]].append(i)
        for f in sorted(os.listdir(pdir)):
            if not f.endswith(".md"):
                continue
            proj = None
            for p in listing:
                if f.startswith(p.replace("/", "__")):
                    proj = p
                    break
            if proj is None:
                bad["prompt file for an unknown repository"] += 1
                continue
            n_files += 1
            _rels, dirset = listing[proj]
            haystack = norm(" ".join(text_of[i] for i in by_proj[proj]))
            for line in open(os.path.join(pdir, f), encoding="utf-8"):
                s = norm(line)
                if not s:
                    continue
                n_lines += 1
                if s in head_lines:
                    continue
                # a directory line: "  path/to/dir  (12)"
                m = re.match(r"^(\S+)\s+\(\d+\)$", s)
                if m and m.group(1) in dirset:
                    continue
                if s.startswith(("# The directories of", "# The reports",
                                 "**id ", "(name, then how many",
                                 "Return a JSON object")):
                    continue
                if s in haystack:
                    continue                       # the reporter wrote it
                bad["prompt line not from the header, the listing or a report"] += 1
                if len(leaks) < 15:
                    leaks.append(f"{f}: {s[:110]}")

    # ---- 2. THE OUTPUTS ---------------------------------------------------- #
    dirs = json.load(open(os.path.join(d, "dirs.json"), encoding="utf-8"))
    terms = json.load(open(os.path.join(d, "terms.json"), encoding="utf-8"))
    unknown_dir = 0
    answer_leak = []
    ungrounded = collections.Counter()
    for i, c in enumerate(cases):
        rels, dirset = listing[c["project"]]
        for x in (dirs.get(str(i)) or {}).get("dirs", []):
            if x and x not in dirset:
                unknown_dir += 1
        path_words = set()
        for r in rels:
            for seg in r[:-3].split("/"):
                path_words.update(TD.split_ident(seg))
        said = {w.lower() for w in WORD.findall(text_of[i] or "")}
        #: THE ONE THAT ACTUALLY MATTERS. `cases.json` holds the answer, and
        #: this is the only place it is read -- to check that the answer did
        #: NOT come back out in the inputs. A term equal to a piece of the
        #: target's own function or file name, which the report never wrote,
        #: is the answer arriving by a route the report never opened.
        tgt = set()
        for piece in TD.split_ident(c.get("qname", "").split(".")[-1]):
            tgt.add(piece)
        for piece in TD.split_ident(os.path.basename(c["file"])[:-3]):
            tgt.add(piece)
        for t in terms.get(str(i), []):
            t = t.lower()
            grounded = (t in said or t in path_words
                        or any(t in w or w in t for w in said if len(w) > 3))
            if t in tgt and not grounded:
                answer_leak.append(f"{c['instance_id']}  {c['file']}::"
                                   f"{c['qname']}   term={t!r}")
            if not grounded:
                ungrounded[t] += 1

    print(f"\n{'=' * 72}\n  PROVENANCE\n{'=' * 72}")
    print(f"  prompts checked          {n_files} file(s), {n_lines:,} non-blank "
          f"line(s)")
    key = "prompt line not from the header, the listing or a report"
    print(f"  lines not traceable to the header, the directory listing, or the "
          f"report itself:  {bad[key]}")
    for l in leaks:
        print(f"      {l}")
    print(f"\n  dirs.json entries naming a directory that does not exist   "
          f"{unknown_dir}")
    print(f"  terms.json entries in NEITHER the report nor any path      "
          f"{sum(ungrounded.values())}"
          + (f"   e.g. {[t for t, _ in ungrounded.most_common(8)]}"
             if ungrounded else ""))
    print(f"\n  terms equal to a piece of the TARGET's own name that the report "
          f"never wrote:  {len(answer_leak)}")
    for l in answer_leak[:15]:
        print(f"      {l}")
    if not answer_leak:
        print("      none -- no case was told its own answer through the terms")
    print("""
  A term in neither place is not automatically contamination -- a model is
  allowed to say `iterate` about a loop nobody named. It is worth LOOKING at:
  if what comes out is the target function's own name, that is the answer
  arriving by a route the report never opened.""")
    return 0


if __name__ == "__main__":
    sys.exit(main())
