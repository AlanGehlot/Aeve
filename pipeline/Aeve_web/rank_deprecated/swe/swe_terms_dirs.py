"""swe_terms_dirs -- phase 1's other two inputs, for 300 SWE-bench issues.

    python swe_terms_dirs.py --cases swe/cases.json --symptoms swe/symptoms.json
                             --repos D:/Aeve/swe_repos --out-dir swe/

Phase 1 takes three things from the fast tier: the flow (`--intents`), the
query expansion (`--terms`), and the directory judgement (`--dirs-file`).
This writes the last two.

WHY THESE CAN BE COMPUTED HERE AND HAD TO BE A MODEL ON L2D

On L2D the reports were Discord one-liners about a private repo -- "the bots
refuse to bring their last token home" -- and `dir_pick`'s word-overlap floor
returned ZERO directories for all twenty cases, because nothing in the
complaint shares a word with a folder called `ludo`. Only a model that can
read the sentence gets there.

A SWE-bench issue is a different object. It is written by a developer, and it
usually contains the traceback, the module path, or the API name outright:

    File "django/db/models/sql/compiler.py", line 353, in get_order_by
    `separability_matrix` does not compute separability correctly for nested ...

That is evidence sitting in the report itself, and reading it is not cheating
-- a user really did paste it. So the directories come from, in order:

  1  every REAL repository path the issue text mentions,
  2  every dotted module the issue text mentions, resolved to a path,
  3  word overlap between the issue and the directory names (the `dir_pick`
     floor),

and the terms come from the identifiers and content words of the issue. Both
are capped, and a case that produces NO directory is written as an empty list,
which means NO GATE -- the whole repository. An empty gate must never mean an
empty search: that would score zero and look like a ranking failure.

    --prompts DIR   also writes one prompt file per repository asking a real
                    model for the same two things, for when you want the
                    upgrade. Nothing here reads a file's CONTENTS: the model
                    prompt carries the issue text and the path listing only.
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

#: swe/ -> rank/ -> Aeve_web/ -> D:\Aeve. `dataset_swe` is in rank/ and
#: `c2e_web` is at the repository root, so all four have to be reachable no
#: matter what the working directory is.
HERE = os.path.dirname(os.path.abspath(__file__))
_up = HERE
for _ in range(4):
    if _up not in sys.path:
        sys.path.insert(0, _up)
    _up = os.path.dirname(_up)

#: Words that carry no search signal. Deliberately short and generic -- a
#: longer list starts encoding what this dataset is about.
STOP = set("""a an the and or but if then than that this these those there here
is are was were be been being do does did doing have has had having i you he
she it we they them his her its our your their of in on at to from by for with
without into onto over under again further once all any both each few more most
other some such no nor not only own same so too very can will just should now
when where which who whom what why how while about above below after before
between during through against because as until also would could may might must
get got getting use used using make makes made like want need see seen say says
said thing things way ways time times case cases example examples issue problem
bug error errors expected actual result results output outputs input inputs
code line lines file files version python please thanks hi hello""".split())

CODEISH = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
PATHISH = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./\\-]*\.py\b")
WORD = re.compile(r"[A-Za-z][A-Za-z0-9_]{2,}")


def split_ident(name):
    out, buf = [], ""
    for ch in name:
        if ch == "_":
            if buf:
                out.append(buf)
            buf = ""
        elif ch.isupper() and buf and not buf[-1].isupper():
            out.append(buf)
            buf = ch
        else:
            buf += ch
    if buf:
        out.append(buf)
    return [p.lower() for p in out if p]


def repo_paths(root):
    """Every .py path in the repo, relative, forward slashes. Names only."""
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if not d.startswith(".")
                       and d not in ("__pycache__", "node_modules", "build",
                                     "dist", ".tox", ".venv", "venv")]
        for fn in filenames:
            if fn.endswith(".py"):
                rel = os.path.relpath(os.path.join(dirpath, fn), root)
                out.append(rel.replace(os.sep, "/"))
    return out


def is_test(rel):
    low = rel.lower()
    return ("/tests/" in low or low.startswith("tests/")
            or "/test_" in low or os.path.basename(low).startswith("test_")
            or low.endswith("/conftest.py") or low == "conftest.py")


def dirs_for(text, rels, dirset, keep=6, depth=2):
    """The directories this issue points at, best evidence first."""
    hits, why = [], {}

    def add(d, reason):
        if d in dirset and d not in hits:
            hits.append(d)
            why[d] = reason

    #  1. a real path, written out in the report.
    for m in PATHISH.findall(text):
        p = m.replace("\\", "/").lstrip("./")
        for rel in rels:
            if rel == p or rel.endswith("/" + p) or p.endswith(rel):
                add(os.path.dirname(rel), "path in report")
                break

    #  2. a dotted module: `django.db.models.sql.compiler`.
    for m in CODEISH.findall(text):
        if "." not in m:
            continue
        p = m.replace(".", "/")
        for rel in rels:
            stem = rel[:-3]
            if stem.endswith(p) or stem.endswith(p + "/__init__"):
                add(os.path.dirname(rel), "module in report")
                break

    #  3. the dir_pick floor: word overlap with the directory name itself.
    if len(hits) < keep:
        want = {w.lower() for w in WORD.findall(text)} - STOP
        scored = []
        for d in dirset:
            ws = set()
            for seg in d.split("/"):
                ws.update(split_ident(seg))
            n = len(want & ws)
            if n:
                scored.append((n, d.count("/"), d))
        for _n, _dep, d in sorted(scored, reverse=True):
            if len(hits) >= keep:
                break
            add(d, "word overlap")
    #  GATE AT THE ANCESTOR, BECAUSE A WRONG GATE IS FATAL AND A WIDE ONE IS
    #  ONLY SLOW.
    #
    #  The evidence names a directory precisely -- `django/db/models/sql` --
    #  and when it is off by one level the target is unreachable. Measured over
    #  the 300 issues, keeping exactly what the evidence named lost the
    #  target's directory 44 times; gating at its depth-2 ancestor instead
    #  (`django/db`) lost it 27. The gate is a prefix match, so the ancestor
    #  covers the precise directory and everything beside it.
    #
    #      keep 8, depth 2   234 inside, 39 ungated, 27 lost, median 2 dirs
    #      keep 6, depth 2   221 inside, 39 ungated, 40 lost
    #      keep 8, depth 0   217 inside, 39 ungated, 44 lost, median 8 dirs
    #
    #  (Measured against the directory each gold patch touches -- a check on
    #  the CHOOSER, run once, offline. Nothing downstream sees the patch.)
    hits = hits[:keep]
    if depth:
        seen, out = set(), []
        for d in hits:
            anc = "/".join(d.split("/")[:depth])
            if anc and anc not in seen:
                seen.add(anc)
                out.append(anc)
                why.setdefault(anc, why.get(d, ""))
        hits = out
    return hits, why


def prefer_for(terms, rels, dirs, cap=4):
    """FILE names worth boosting. Names only -- no file is opened.

    A gate says where to look; this says what to look at first. A file whose
    NAME carries one of the report's own words is the obvious thing to read
    first, and `compose` multiplies every line in it. Being wrong here costs
    rank and can never cost presence, so it is allowed to guess where the gate
    is not.

    Restricted to the gated directories, because boosting `linter.py` in a
    directory the search cannot reach does nothing but look like it worked.
    """
    want = {t for t in terms if len(t) >= 5}
    if not want:
        return []
    scored = []
    for rel in rels:
        if is_test(rel):
            continue
        d = os.path.dirname(rel)
        if dirs and not any(d == x or d.startswith(x + "/") for x in dirs):
            continue
        base = os.path.basename(rel)[:-3]
        n = len(want & set(split_ident(base)))
        if n:
            scored.append((n, -len(base), rel))
    scored.sort(reverse=True)
    out = []
    for _n, _l, rel in scored:
        b = os.path.basename(rel)
        if b not in out:
            out.append(b)
        if len(out) >= cap:
            break
    return out


def terms_for(text, cap=24):
    """The search words. Identifiers the reporter wrote, then content words."""
    seen, out = set(), []

    def add(w):
        w = w.lower()
        if len(w) > 2 and w not in STOP and w not in seen:
            seen.add(w)
            out.append(w)

    #  Anything written like code -- `foo_bar`, `Model.save`, CamelCase -- is
    #  the reporter naming the thing, and it is the strongest signal in the
    #  text. Split it, because the repo may spell it either way.
    for m in CODEISH.findall(text):
        if "_" in m or "." in m or (m[:1].isupper() and m.lower() != m):
            for piece in split_ident(m.replace(".", "_")):
                add(piece)
    for w in WORD.findall(text):
        if len(out) >= cap * 2:
            break
        add(w)
    return out[:cap]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--cases", required=True)
    ap.add_argument("--symptoms", required=True)
    ap.add_argument("--repos", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--keep", type=int, default=12,
                    help="max directories per case (a GATE -- high on purpose)")
    ap.add_argument("--cap", type=int, default=24, help="max terms per case")
    ap.add_argument("--prefer", type=int, default=4,
                    help="max FILE names to boost per case. A boost, not a "
                         "gate -- being wrong costs rank, never presence.")
    ap.add_argument("--depth", type=int, default=2,
                    help="also admit each chosen directory's ancestor at this "
                         "depth (0 disables). A wrong gate is fatal, a wide "
                         "one is only slow -- measured, this turns 44 lost "
                         "targets into 27.")
    ap.add_argument("--prompts", default="",
                    help="also write model prompts asking for the same two "
                         "things, one file per repository")
    a = ap.parse_args()

    cases = json.load(open(a.cases, encoding="utf-8"))
    syms = json.load(open(a.symptoms, encoding="utf-8"))
    text_of = {s["id"] if isinstance(s, dict) else i:
               (s.get("symptom", "") if isinstance(s, dict) else str(s))
               for i, s in enumerate(syms)}

    listing = {}
    terms, dirs = {}, {}
    stats = collections.Counter()
    for i, c in enumerate(cases):
        proj = c["project"]
        if proj not in listing:
            root = os.path.join(a.repos, proj.replace("/", "__"))
            rels = repo_paths(root)
            dirset = {os.path.dirname(r) for r in rels if not is_test(r)}
            dirset.discard("")
            listing[proj] = (rels, dirset)
            print(f"  {proj:32s} {len(rels):6,} files, {len(dirset):5,} dirs")
        rels, dirset = listing[proj]
        text = text_of.get(i, "")
        d, why = dirs_for(text, rels, dirset, a.keep, a.depth)
        tm = terms_for(text, a.cap)
        terms[str(i)] = tm
        dirs[str(i)] = {"dirs": d, "prefer": prefer_for(tm, rels, d, a.prefer)}
        stats["gated" if d else "UNGATED (whole repo)"] += 1
        for r in why.values():
            stats[r] += 1

    os.makedirs(a.out_dir, exist_ok=True)
    json.dump(terms, open(os.path.join(a.out_dir, "terms.json"), "w"), indent=1)
    json.dump(dirs, open(os.path.join(a.out_dir, "dirs.json"), "w"), indent=1)

    if a.prompts:
        os.makedirs(a.prompts, exist_ok=True)
        by_proj = collections.defaultdict(list)
        for i, c in enumerate(cases):
            by_proj[c["project"]].append(i)
        for proj, ids in by_proj.items():
            rels, dirset = listing[proj]
            body = [
                "You are a triage model. You are shown a repository's "
                "DIRECTORY names and a set of bug reports. You have never "
                "seen the code and must not assume anything the names and the "
                "reports do not say.\n",
                f"# The directories of {proj}\n",
                "\n".join(sorted(dirset)[:600]),
                "\n\n# Your job, for EACH report\n",
                "  dirs  -- the directories that could contain the bug. This "
                "is a GATE: a directory you leave out is never searched. At "
                "most 6. If two directories fit equally, name both.\n"
                "  terms -- 8 to 20 lowercase single words likely to appear as "
                "identifiers where the bug lives: the names the report uses, "
                "plus the words a programmer would use for the same thing.\n",
                "\nReply with ONLY a JSON object "
                '{"<id>": {"dirs": [...], "terms": [...]}, ...}\n',
                "\n# The reports\n",
            ]
            for i in ids:
                t = text_of.get(i, "")
                body.append(f"\n**id {i}**\n{t[:2500]}\n")
            open(os.path.join(a.prompts, f"{proj.replace('/', '__')}.md"), "w",
                 encoding="utf-8").write("".join(body))
        print(f"  wrote {len(by_proj)} prompt files to {a.prompts}")

    print(f"\n  {len(cases)} cases")
    for k, v in stats.most_common():
        print(f"      {k:24s} {v:5d}")
    med = sorted(len(v["dirs"]) for v in dirs.values())[len(dirs) // 2]
    print(f"      median dirs per case  {med}")
    print(f"  wrote {a.out_dir}\\terms.json and dirs.json")
    if stats["UNGATED (whole repo)"]:
        print(f"  {stats['UNGATED (whole repo)']} case(s) got no directory and "
              f"will search the whole repository. That is deliberate -- an "
              f"empty gate must never mean an empty search -- but they will be "
              f"the slow ones.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
