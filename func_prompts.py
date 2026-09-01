"""func_prompts -- the candidate pool as a prompt. One case, one call, or two.

WHERE THE TOKENS ACTUALLY GO

Measured on `check_unique_id`, the worst case in the ha_core set:

    2,768 functions   13 dirs   107 files
      directory names          417 chars
      file names             1,414 chars
      FUNCTION NAMES        79,531 chars    76% of the prompt
      JSON syntax           23,819 chars    23%
                            105,181 chars ~ 30,000 tokens

So shortening paths -- the obvious move, and the one this was about to build
-- would have saved 0.4%. The cost is function names, and only ONE lossless
saving survived contact with the numbers:

  NO JSON        quotes, brackets and `indent=1` newlines carry nothing a
                 model needs. Measured: 105,181 -> 90,619 chars, 14%.

  DEDUPLICATE    tried, and it made things WORSE. See `render_functions`.

14% moves the median from 1,861 to 1,591 tokens and takes three mid-sized
cases under the 2,000 line. It does nothing for the tail: `check_unique_id` is
still 25,891 tokens. Compression was never going to close a 15x gap -- only
sending fewer functions can.

THE SECOND STAGE, AND WHY IT IS A FILE STAGE

The tail needs fewer functions, and fewer functions means a filter, and a
filter can lose the answer. What makes this one defensible is the arithmetic
above: the 107 FILE names cost 1,414 chars. A stage that asks "which of these
files could hold it" costs ~570 tokens including directories, against ~30,000
for the functions.

A directory stage was the first idea and it is worse: 13 directories is too
coarse to cut 2,768 functions, and `--dirs` was already measured -- it removed
82% of the candidate LINES and moved no case into the top 50.

It is still a gate. If the target's file is not returned, that case is dead and
no downstream work recovers it. That is why `two_stage` writes the file prompts
for ALL twenty cases, not just the three that need it: the gate can be measured
against the known answers before anything depends on it. Measure first.

    python func_prompts.py one   logs/funcs.json cases-select.json --out logs/p1
    python func_prompts.py files logs/funcs.json cases-select.json --out logs/p1
    python func_prompts.py score logs/p1.files.jsonl replies.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys

CHARS_PER_TOK = 3.5

ASK_FUNCS = """\
A user reported a bug in a codebase. The search has already been narrowed to \
the component they named: every function listed below contains at least one \
line that could be the buggy one, and the buggy line is guaranteed to be \
inside one of them.

Return the functions most likely to CONTAIN the buggy line.

Use the directory and file names as evidence. A path that cannot plausibly \
hold this bug is a reason to skip everything under it. The report describes an \
EFFECT the user can see; the bug is a small edit to a single line - a \
comparison flipped, a boundary off by one, a wrong dictionary key, a missing \
await, the wrong exception, an inverted return. Nobody has told you which; \
infer it from the effect, then decide which function would perform that \
operation.

HOW THE LIST IS WRITTEN
  A line "dir/file.py: a, b, c" means those functions are in that file. The \
same function name can appear in several files; they are different functions.

Choose only from the list. Reply with JSON only, best first:
{"likely": ["dir/file.py::function", ...]}"""

ASK_FILES = """\
A user reported a bug in a codebase. Below is every FILE that contains at \
least one candidate line. The buggy line is guaranteed to be in one of them.

Return the files that could plausibly contain it, judging by what the paths \
say the code is for, and by what the report describes.

BE GENEROUS. A file you leave out is removed from the search completely and \
cannot be recovered later. Returning fifteen files when five would do costs \
almost nothing; missing the right one costs everything. When unsure, include \
it.

Reply with JSON only, most likely first:
{"files": ["dir/file.py", ...]}"""


# --------------------------------------------------------------------------
def load(funcs_path, cases_path, style="vague"):
    cases = json.load(open(cases_path, encoding="utf-8"))
    cases = cases.get("cases", cases) if isinstance(cases, dict) else cases
    sym = {}
    for c in cases:
        k = c.get("qname") or c.get("file")
        sym[k] = (c.get("symptoms") or {}).get(style) or c.get("symptom") or ""
    return json.load(open(funcs_path, encoding="utf-8")), sym


def by_file(entry):
    """{dir/file.py: [function, ...]} for one case's pool."""
    out = {}
    for key, _n in entry["by_lines"]:
        path, _, fn = key.partition("::")
        out.setdefault(path.replace("\\", "/"), set()).add(fn)
    return {p: sorted(v) for p, v in sorted(out.items())}


def render_functions(files):
    """Plain text, one line per file. No JSON, and NO DEDUPLICATION.

    Dropping JSON is worth 15-20%: quotes, brackets and `indent=1` newlines
    carry nothing a model needs.

    Deduplicating was worth MINUS 4%, and the arithmetic says it always will
    be. `check_unique_id`s 2,768 functions are 1,603 distinct names, so
    inverting to `name -> files` looked like an obvious win. It is not: in this
    layout a path is written ONCE per file and amortised over every name in it,
    so a name costs only its own ~29 characters -- while inverting pays a ~40
    character path for every occurrence. Since paths are longer than names,
    inversion is strictly worse no matter how much repetition there is.
    Measured: 105,181 -> 108,899 chars. Removed.
    """
    return "\n".join(f"{p}: {', '.join(fns)}" for p, fns in files.items())


def render_files(files):
    """Just the paths, grouped by directory. The whole point is that this is
    tiny -- 107 files is 1,414 characters where their functions are 79,531."""
    tree = {}
    for p in files:
        d, f = os.path.split(p)
        tree.setdefault(d or ".", []).append(f)
    return "\n".join(f"{d}/: {', '.join(sorted(v))}"
                     for d, v in sorted(tree.items()))


def prompt_funcs(sym, files):
    return (f"{ASK_FUNCS}\n\nREPORT\n{sym}\n\nCANDIDATE FUNCTIONS\n"
            + render_functions(files))


def prompt_files(sym, files):
    return (f"{ASK_FILES}\n\nREPORT\n{sym}\n\nCANDIDATE FILES\n"
            + render_files(files))


# --------------------------------------------------------------------------
def cmd_one(a):
    """One call per case. Every function, compressed but complete."""
    entries, sym = load(a.funcs, a.cases, a.style)
    rows = []
    for e in entries:
        files = by_file(e)
        rows.append({
            "case": e["case"], "n_functions": e["functions"],
            "n_files": len(files),
            "prompt": prompt_funcs(sym.get(e["case"], ""), files),
            "_answer_do_not_send": e["target_function"],
        })
    return write(rows, a.out + ".one.jsonl", "prompt")


def cmd_files(a):
    """Stage one: which FILES could hold it. Written for all twenty cases so
    the gate can be measured against the known answers before it is trusted."""
    entries, sym = load(a.funcs, a.cases, a.style)
    rows = []
    for e in entries:
        files = by_file(e)
        tgt = (e["target_function"] or "").partition("::")[0].replace("\\", "/")
        rows.append({
            "case": e["case"], "n_functions": e["functions"],
            "n_files": len(files),
            "prompt": prompt_files(sym.get(e["case"], ""), files),
            "_answer_file_do_not_send": tgt,
            "_answer_function_do_not_send": e["target_function"],
        })
    return write(rows, a.out + ".files.jsonl", "prompt")


def cmd_stage2(a):
    """Stage two: the functions of the files stage one returned."""
    entries, sym = load(a.funcs, a.cases, a.style)
    picked = json.load(open(a.replies, encoding="utf-8"))
    rows = []
    for e in entries:
        files = by_file(e)
        keep = picked.get(e["case"]) or []
        keep = keep.get("files", []) if isinstance(keep, dict) else keep
        keep = {k.replace("\\", "/") for k in keep}
        sub = {p: v for p, v in files.items() if p in keep} or files
        rows.append({
            "case": e["case"], "n_functions": sum(len(v) for v in sub.values()),
            "n_files": len(sub),
            "prompt": prompt_funcs(sym.get(e["case"], ""), sub),
            "_answer_do_not_send": e["target_function"],
            "_target_file_survived": (
                (e["target_function"] or "").partition("::")[0]
                .replace("\\", "/") in sub),
        })
    return write(rows, a.out + ".two.jsonl", "prompt")


def cmd_score(a):
    """Did the gate keep the answer? Ask before building on it."""
    rows = [json.loads(l) for l in open(a.jsonl, encoding="utf-8")]
    rep = json.load(open(a.replies, encoding="utf-8"))
    kept = miss = 0
    for r in rows:
        got = rep.get(r["case"]) or []
        got = got.get("files", []) if isinstance(got, dict) else got
        got = {g.replace("\\", "/") for g in got}
        tgt = r.get("_answer_file_do_not_send")
        ok = tgt in got
        kept += ok
        miss += not ok
        print(f"  {'KEPT' if ok else 'LOST':4s}  {str(r['case'])[:38]:40s} "
              f"{len(got):3d} of {r['n_files']:3d} files   {tgt}")
    print(f"\n  TARGET FILE SURVIVED  {kept}/{len(rows)}")
    if miss:
        print("  Every LOST case is dead -- no later stage can recover it. "
              "That is the cost of the gate, and it is the number to judge "
              "the two-stage design on.")
    return 0


def write(rows, path, field):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"{'case':42s} {'funcs':>6s} {'files':>6s} {'chars':>9s} {'~tok':>8s}")
    tot = 0
    for r in sorted(rows, key=lambda r: len(r[field])):
        t = len(r[field]) / CHARS_PER_TOK
        tot += t
        flag = "" if t <= 2000 else "   <-- over 2k"
        print(f"{str(r['case'])[:40]:42s} {r['n_functions']:6,} "
              f"{r['n_files']:6,} {len(r[field]):9,} {t:8,.0f}{flag}")
    over = sum(1 for r in rows if len(r[field]) / CHARS_PER_TOK > 2000)
    print(f"\n  wrote {path}")
    print(f"  {len(rows)} case(s), {over} over 2,000 tokens, "
          f"median ~{sorted(len(r[field]) / CHARS_PER_TOK for r in rows)[len(rows) // 2]:,.0f}")
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=("one", "files", "stage2", "score"))
    ap.add_argument("funcs", help="logs/funcs.json (or the .jsonl for score)")
    ap.add_argument("cases", nargs="?", default="cases-select.json")
    ap.add_argument("--replies", default="", help="stage2/score: the model's reply JSON {case: [...]}")
    ap.add_argument("--style", default="vague")
    ap.add_argument("--out", default="logs/p")
    a = ap.parse_args()
    if a.cmd == "score":
        a.jsonl = a.funcs
        return cmd_score(a)
    if a.cmd == "stage2":
        return cmd_stage2(a)
    return cmd_one(a) if a.cmd == "one" else cmd_files(a)


if __name__ == "__main__":
    sys.exit(main())
