"""swe_dir_prompts -- the prompt files to paste into a fast model, and the
importer that turns its replies into dirs.json and terms.json.

    python swe_dir_prompts.py --dir swe --repos D:/Aeve/swe_repos --out swe/prompts
    ...paste each file into the model, save each reply as <same name>.json...
    python swe_dir_prompts.py --import swe/prompts --dir swe

WHY A MODEL AND NOT THE HEURISTIC

`swe_terms_dirs.py` can read a path or a dotted module straight out of an issue,
and that is real evidence -- a developer pasted it. But measured over the 300
issues it fired on only 123 of them; the other 1,206 directory picks came from
`dir_pick`'s word-overlap floor, which exists to be the FLOOR a model has to
beat, not the answer. And when nothing overlaps it returns nothing:

    "Raise error when blueprint name contains a dot"   ->   []

no path, no module, and `blueprint` does not match the directory `flask`. A
model reading the listing answers `src/flask` immediately. That is 39 issues
with no gate at all and 25 gated wrong.

WHAT THE MODEL IS ALLOWED TO SEE

The issue text, and the DIRECTORY NAMES of the repository with a count of the
Python files in each. No file contents, no `cases.json`, no patch. A chooser
that has seen the code proves nothing about one that has seen a listing.

The prompts are batched per repository, 20 issues each, because a hundred
Django issues in one context is where a model starts answering from memory of
the earlier ones.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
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

HEAD = """\
You are a bug-triage model. You are shown one repository's DIRECTORY NAMES and
a set of real bug reports filed against it. You have never seen the code and
must not assume anything the names and the reports do not say.

For each report, return two things.

dirs -- the directories that could contain the bug.

  THIS IS A GATE, NOT A GUESS. Only the directories you name are searched. A
  directory you leave out can never be searched, so the bug can never be found
  there. Leaving out the right directory is the single worst thing you can do
  here; naming one extra directory only costs a little search time.

  So: when a report is ambiguous, or when two directories could equally well
  hold what it describes, NAME BOTH. Never return an empty list -- if the
  report tells you nothing, name the directories that hold the bulk of the
  project's logic.

  1 to 4 entries. Each MUST be copied exactly from the directory list below.
  Prefer the specific directory over its parent when the report points at one.

terms -- 8 to 16 lowercase single words likely to appear as IDENTIFIERS in the
  code where this bug lives: the names the report itself uses, plus the words a
  programmer would use for the same concept. Single words only, no underscores,
  no dotted paths, no phrases.

Reply with ONLY a JSON object, no prose and no code fences:

  {"<id>": {"dirs": ["...", "..."], "terms": ["...", "..."]}, ...}

one entry per id below, using the ids exactly as given.
"""


def write_prompts(cases, text_of, repos, out_dir, batch=20, max_chars=2200,
                  max_dirs=400):
    by_proj = collections.defaultdict(list)
    for i, c in enumerate(cases):
        by_proj[c["project"]].append(i)
    os.makedirs(out_dir, exist_ok=True)
    written = []
    for proj, ids in sorted(by_proj.items()):
        root = os.path.join(repos, proj.replace("/", "__"))
        rels = TD.repo_paths(root)
        counts = collections.Counter(
            os.path.dirname(r) for r in rels if not TD.is_test(r))
        counts.pop("", None)
        listing = sorted(counts.items())
        if len(listing) > max_dirs:
            #: Keep the ones that hold the code. A directory with one file is
            #: rarely the answer and there are hundreds of them in sympy.
            listing = sorted(sorted(counts.items(), key=lambda kv: -kv[1])
                             [:max_dirs])
        dir_block = "\n".join(f"  {d}  ({n})" for d, n in listing)
        for b in range(0, len(ids), batch):
            chunk = ids[b:b + batch]
            name = f"{proj.replace('/', '__')}__{b // batch:02d}.md"
            body = [HEAD,
                    f"\n# The directories of {proj}",
                    f"  (name, then how many Python files it holds"
                    + (f"; the {max_dirs} largest are listed"
                       if len(counts) > max_dirs else "") + ")\n",
                    dir_block,
                    "\n\n# The reports\n"]
            for i in chunk:
                t = " ".join((text_of[i] or "").split())
                if len(t) > max_chars:
                    t = t[:max_chars] + " ... [truncated]"
                body.append(f"\n**id {i}**\n{t}\n")
            body.append(f"\n\nReturn a JSON object with exactly "
                        f"{len(chunk)} entries, for ids "
                        f"{', '.join(str(i) for i in chunk)}. Nothing else.\n")
            p = os.path.join(out_dir, name)
            open(p, "w", encoding="utf-8").write("".join(body))
            written.append((p, len(chunk), len(listing)))
    for p, n, nd in written:
        print(f"  {os.path.basename(p):44s} {n:3d} report(s), "
              f"{nd:4d} directories")
    print(f"\n  wrote {len(written)} prompt file(s) to {out_dir}")
    print(f"  Paste each into the model and save its reply next to it as "
          f"<same name>.json")
    return written


def _strip(raw):
    """Models add fences and prose however firmly you ask them not to."""
    s = raw.strip()
    if "```" in s:
        parts = [p for p in s.split("```") if p.strip()]
        for p in parts:
            p = p.strip()
            if p.startswith("json"):
                p = p[4:]
            if p.lstrip().startswith("{"):
                s = p
                break
    i, j = s.find("{"), s.rfind("}")
    return s[i:j + 1] if i >= 0 and j > i else s


def do_import(prompt_dir, d, cases, repos, keep_heuristic=True):
    """Replies -> dirs.json + terms.json, validated against the real listing."""
    dirsets = {}
    for c in cases:
        proj = c["project"]
        if proj not in dirsets:
            root = os.path.join(repos, proj.replace("/", "__"))
            rels = TD.repo_paths(root)
            dirsets[proj] = ({os.path.dirname(r) for r in rels
                              if not TD.is_test(r)} - {""}, rels)

    old_dirs, old_terms = {}, {}
    for name, box in (("dirs.json", "d"), ("terms.json", "t")):
        p = os.path.join(d, name)
        if os.path.isfile(p):
            v = json.load(open(p, encoding="utf-8"))
            if box == "d":
                old_dirs = v
            else:
                old_terms = v

    got_d, got_t = {}, {}
    bad_dir = collections.Counter()
    files = sorted(f for f in os.listdir(prompt_dir) if f.endswith(".json"))
    for f in files:
        raw = open(os.path.join(prompt_dir, f), encoding="utf-8").read()
        try:
            obj = json.loads(_strip(raw))
        except Exception as ex:                                # noqa: BLE001
            print(f"  {f}: NOT VALID JSON ({ex}) -- skipped")
            continue
        for k, v in obj.items():
            try:
                ci = int(k)
            except ValueError:
                continue
            if ci >= len(cases):
                continue
            proj = cases[ci]["project"]
            valid, rels = dirsets[proj]
            byfile = {r[:-3] for r in rels}          # stems, for the next bit
            ds = []
            for x in (v.get("dirs") or []):
                x = str(x).strip().replace("\\", "/").strip("/")
                if x in valid:
                    if x not in ds:
                        ds.append(x)
                    continue
                #: A NAMED FILE IS A NAMED DIRECTORY. Asked for directories, a
                #: model answers `sklearn/base` or `sklearn/pipeline` -- which
                #: are real MODULES (`sklearn/base.py`), not directories.
                #: Dropping those throws away a correct answer over a category
                #: error, so a stem that resolves to a real file becomes the
                #: directory that holds it.
                stem = x[:-3] if x.endswith(".py") else x
                if stem in byfile:
                    d2 = os.path.dirname(stem)
                    if d2 in valid and d2 not in ds:
                        ds.append(d2)
                    continue
                if x:
                    bad_dir[f"{proj}:{x}"] += 1
            #: NORMALISE RATHER THAN REJECT. The prompt asks for single bare
            #: words and a model returns `version_info`, `__version__`,
            #: `LooseVersion` anyway. Those are useful -- they are what the
            #: reporter actually typed -- so keep the whole token AND its
            #: pieces: the repo may spell it either way, and `_expand_terms`
            #: drops whatever this repo does not speak.
            ts = []
            for x in (v.get("terms") or []):
                x = str(x).strip().strip("`'\"").lower()
                if not x or " " in x or "/" in x:
                    continue
                for piece in ([x] + TD.split_ident(x.strip("_"))
                              if ("_" in x or x != x.lower()) else [x]):
                    piece = piece.strip("_")
                    if len(piece) > 2 and piece not in ts:
                        ts.append(piece)
            if ds:
                got_d[str(ci)] = {"dirs": ds[:6], "prefer": []}
            if ts:
                got_t[str(ci)] = ts[:24]

    # prefer is derived from the model's own terms, restricted to its own gate
    for k, v in got_d.items():
        v["prefer"] = TD.prefer_for(got_t.get(k, []),
                                    dirsets[cases[int(k)]["project"]][1],
                                    v["dirs"])

    n = len(cases)
    missing = [i for i in range(n) if str(i) not in got_d]
    if keep_heuristic:
        for i in missing:
            if str(i) in old_dirs:
                got_d[str(i)] = old_dirs[str(i)]
        for i in range(n):
            if str(i) not in got_t and str(i) in old_terms:
                got_t[str(i)] = old_terms[str(i)]
    json.dump(got_d, open(os.path.join(d, "dirs.json"), "w"), indent=1)
    json.dump(got_t, open(os.path.join(d, "terms.json"), "w"), indent=1)

    print(f"\n  {len(files)} reply file(s)")
    print(f"  dirs   from the model: {n - len(missing)}/{n}"
          + (f", {len([i for i in missing if str(i) in old_dirs])} kept from "
             f"the heuristic, {len([i for i in missing if str(i) not in old_dirs])}"
             f" EMPTY (whole repo)" if missing else ""))
    print(f"  terms  from the model: "
          f"{sum(1 for i in range(n) if str(i) in got_t)}/{n}")
    empties = [i for i in range(n) if not (got_d.get(str(i)) or {}).get("dirs")]
    if empties:
        print(f"  {len(empties)} case(s) end up with NO gate -- those search "
              f"the whole repository, which is\n  the correct reading of "
              f"'the chooser could not tell', not an error.")
    if bad_dir:
        print(f"\n  {sum(bad_dir.values())} invented director(ies) were "
              f"DROPPED -- they are not in the repo:")
        for k, v in bad_dir.most_common(10):
            print(f"      {k}  x{v}")
    print(f"\n  wrote {d}\\dirs.json and terms.json")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dir", required=True)
    ap.add_argument("--repos", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--import", dest="imp", default="",
                    help="the folder holding the model's <name>.json replies")
    ap.add_argument("--batch", type=int, default=20)
    ap.add_argument("--max-chars", type=int, default=2200)
    ap.add_argument("--max-dirs", type=int, default=400)
    ap.add_argument("--no-fallback", action="store_true",
                    help="do not keep the heuristic's answer for a case the "
                         "model did not cover")
    a = ap.parse_args()

    cases = json.load(open(os.path.join(a.dir, "cases.json"), encoding="utf-8"))
    syms = json.load(open(os.path.join(a.dir, "symptoms.json"), encoding="utf-8"))
    text_of = [s.get("symptom", "") if isinstance(s, dict) else str(s)
               for s in syms]

    if a.imp:
        do_import(a.imp, a.dir, cases, a.repos, not a.no_fallback)
    else:
        write_prompts(cases, text_of, a.repos,
                      a.out or os.path.join(a.dir, "prompts"),
                      a.batch, a.max_chars, a.max_dirs)
    return 0


if __name__ == "__main__":
    sys.exit(main())
