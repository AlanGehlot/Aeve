"""Local finds the haystack. A model reads the needles.

    local   generation          18k files -> ~60 functions      presence 100%
    local   compact graph       decisions only, ~2k tokens
    MODEL   pass 1              symptom + graph -> 10 suspects
    local   source of those 10, bounded
    MODEL   pass 2              -> file:line + why + predicted fix
    local   score

THE COST LAW. Anything O(codebase) is local: presence, dataflow, oddity,
capability. Anything O(shortlist) may be a model call. That is not a preference,
it is what makes the bill finite.

PRESENCE IS NEVER THE MODEL'S JOB. The pool is produced locally and is already
20/20; the model only reorders inside it. If the model is unavailable the tool
returns a ranked pool instead of an answer -- worse, not broken.

Pauses like `pipeline.py`: writes a prompt, waits for a reply file, resumes.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sys

_H = os.path.dirname(os.path.abspath(__file__))
for _d in (os.path.join(_H, "thinking"), _H, os.path.dirname(_H)):
    if os.path.isdir(_d) and _d not in sys.path:
        sys.path.insert(0, _d)

OUT = os.environ.get("RIG_OUT", "out")
os.makedirs(OUT, exist_ok=True)
TOPN = int(os.environ.get("HYBRID_TOPN", "10"))
POOLN = int(os.environ.get("HYBRID_POOL", "60"))
#: FOLD WHEN THE POOL IS BIG. Below this the map costs more than the territory.
FOLD_AT = int(os.environ.get("HYBRID_FOLD_AT", "80"))
FILES_KEEP = int(os.environ.get("HYBRID_FILES", "4"))


def p(*a):
    print(*a, flush=True)


def read_reply(path):
    if not os.path.isfile(path):
        return None
    t = open(path, encoding="utf-8", errors="replace").read().strip()
    if not t:
        return None
    m = re.search(r"```(?:json)?\s*(.*?)```", t, re.S)
    if m:
        t = m.group(1).strip()
    i, j = t.find("{"), t.rfind("}")
    if i >= 0 and j > i:
        t = t[i:j + 1]
    try:
        return json.loads(t)
    except json.JSONDecodeError as e:
        raise SystemExit(f"\n  {path} is not valid JSON ({e})\n")


def pause(stage, prompt_path, reply_path, note):
    p("\n" + "=" * 72)
    p(f"  PAUSED at {stage}")
    p("=" * 72)
    p(f"  1. open   {os.path.abspath(prompt_path)}")
    p(f"  2. paste into the model")
    p(f"  3. save the reply to   {os.path.abspath(reply_path)}")
    p(f"  4. re-run:  python hybrid.py")
    p(f"\n  {note}\n")
    sys.exit(0)


def func_source(root, key, cap=40):
    rel, fn = key.split("::", 1)
    path = os.path.join(root, *rel.split("/"))
    try:
        src = open(path, encoding="utf-8", errors="replace").read().splitlines()
    except OSError:
        return []
    import ast
    try:
        tree = ast.parse("\n".join(src))
    except SyntaxError:
        return []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == fn:
            lo = node.lineno - 1
            hi = min(len(src), getattr(node, "end_lineno", lo + cap))
            return [(i + 1, src[i]) for i in range(lo, min(hi, lo + cap))]
    return []


def main():
    import rig, best_cn, cpg, linker, web_locator as WL
    web = WL._web(rig.ROOT)
    L = linker.build(rig.ROOT, verbose=False)
    p(f"  corpus {rig.ROOT}   {len(rig.CASES)} cases")

    b = io.StringIO()
    with contextlib.redirect_stdout(b):
        d = rig.run("local", **best_cn.BEST)
    ranks, orders = d["ranks"], d["orders"]
    pres = sum(1 for r in ranks if r > 0)
    p(f"  local phase 1: presence {pres}/{len(ranks)}   median pool {d['funcs']}")

    odd = {}
    for (sc, w, o, why, fi, li, nh) in (rig.STATE.get("_rows") or []):
        pass

    pools = {c["id"]: [(k, n + 1) for n, k in enumerate(keys)]
             for c, keys in zip(rig.CASES, orders)}
    big = [i for i, pl in pools.items() if len(pl) > FOLD_AT]

    # ---------------- pass 0: the map, only when the pool is big -------
    chosen = {}
    if big:
        r0 = read_reply(os.path.join(OUT, "hybrid0_reply.json"))
        if r0 is None:
            blocks = []
            for c in rig.CASES:
                i = c["id"]
                if i not in big:
                    continue
                blocks.append(f"{'='*64}\nCASE {i}\nREPORT: {rig.SYMP[i]}\n\n"
                              f"{cpg.fold(pools[i], rig.ROOT)}\n")
            head = [
                "Narrow a bug report to a few FILES.",
                "",
                "Each case gives the report and a map of where a local search",
                "found candidates: folder, file, how many candidates it holds,",
                "its best rank `#n`, and a few function names. No source.",
                "",
                "Pick the files most likely to contain the bug. Read the report",
                "as expected vs observed and ask which component PRODUCES the",
                "thing that went wrong -- not which one shares its words.",
                "",
                f"Return at most {FILES_KEEP} files per case, best first.",
                "",
                'Reply with ONLY JSON: {"0": ["path/to/file.py", ...], ...}',
                "",
            ]
            path = os.path.join(OUT, "hybrid0_prompt.txt")
            open(path, "w", encoding="utf-8").write("\n".join(head) + "\n".join(blocks))
            kb = os.path.getsize(path) / 1000
            pause("PASS 0 (which files)", path,
                  os.path.join(OUT, "hybrid0_reply.json"),
                  f"{kb:.0f} KB, ~{kb*1000/3.4:,.0f} tokens for {len(big)} large "
                  f"cases. The map, not the territory -- only the files chosen "
                  f"here are ever expanded.")
        chosen = {int(k): v for k, v in r0.items()}
        keptn = []
        for i in big:
            want = set(chosen.get(i, []))
            pools[i] = [(k, r) for k, r in pools[i]
                        if k.split("::", 1)[0] in want] or pools[i][:POOLN]
            keptn.append(len(pools[i]))
        p(f"  PASS 0  folded {len(big)} big pools -> median "
          f"{sorted(keptn)[len(keptn)//2]} candidates")

    # ---------------- pass 1 ------------------------------------------
    r1 = read_reply(os.path.join(OUT, "hybrid1_reply.json"))
    if r1 is None:
        blocks = []
        for c in rig.CASES:
            i = c["id"]
            pool = pools[i][:POOLN]
            g = cpg.render(pool, rig.ROOT, web, link=L)
            blocks.append(f"{'='*64}\nCASE {i}\nREPORT: {rig.SYMP[i]}\n\n{g}\n")
        head = [
            "You are finding which function contains a bug.",
            "",
            "For each case you get the report and a GRAPH of candidate functions,",
            "already narrowed by a local search. The graph shows each function's",
            "signature, its DECISIONS (predicates that could be mutated into a",
            "bug) and what each decision gates, plus what it calls. `#n` is the",
            "local search's rank -- an opinion, often wrong, not an authority.",
            "",
            "Work like a debugger, not like a search engine:",
            "  - read the report as expected vs observed, and name the deviation",
            "    (non-termination / off-by-one / wrong count / empty / crash)",
            "  - find where that observable is PRODUCED, then work backwards",
            "  - a decision that cannot cause the observable is out: a line that",
            "    gates nothing cannot produce a symptom",
            "  - prefer a decision whose mutation would produce EXACTLY the",
            "    reported deviation",
            "",
            f"Return the {TOPN} most likely FUNCTIONS per case, best first.",
            "",
            'Reply with ONLY JSON: {"0": ["file.py::func", ...], "1": [...]}',
            "Use the exact `file::function` strings implied by the graph.",
            "",
        ]
        path = os.path.join(OUT, "hybrid1_prompt.txt")
        open(path, "w", encoding="utf-8").write("\n".join(head) + "\n".join(blocks))
        kb = os.path.getsize(path) / 1000
        pause("PASS 1 (which function)", path,
              os.path.join(OUT, "hybrid1_reply.json"),
              f"{kb:.0f} KB, ~{kb*1000/3.4:,.0f} tokens for {len(rig.CASES)} cases "
              f"({POOLN} functions each, decisions only -- no source).")

    # score pass 1
    hit1 = []
    for c, keys in zip(rig.CASES, orders):
        want = f'{c["file"]}::{c["qname"]}'
        got = r1.get(str(c["id"])) or []
        hit1.append(got.index(want) + 1 if want in got else 0)
    p(f"\n  PASS 1  target in the model's {TOPN}: "
      f"{sum(1 for x in hit1 if x)}/{len(hit1)}   "
      f"first {sum(1 for x in hit1 if x == 1)}")

    # ---------------- pass 2 ------------------------------------------
    r2 = read_reply(os.path.join(OUT, "hybrid2_reply.json"))
    if r2 is None:
        blocks = []
        for c in rig.CASES:
            i = c["id"]
            got = (r1.get(str(i)) or [])[:TOPN]
            blocks.append(f"{'='*64}\nCASE {i}\nREPORT: {rig.SYMP[i]}\n")
            for k in got:
                blocks.append(f"\n--- {k}")
                for ln, text in func_source(rig.ROOT, k):
                    blocks.append(f"{ln:>5}  {text}")
            blocks.append("")
        head = [
            "You shortlisted these functions. Now name the exact line.",
            "",
            "For each case: the report, then the source of the candidates.",
            "",
            "Method:",
            "  - restate the report as expected vs observed",
            "  - find the decision whose mutation produces exactly that",
            "  - if the report contains NUMBERS, substitute them and check the",
            "    arithmetic reproduces the reported wrong value. That is proof,",
            "    not a guess -- prefer a line you can confirm this way",
            "",
            "SAY WHEN YOU CANNOT PROVE IT. An answer you verified by",
            "substitution is worth more than a confident guess, and a caller",
            "who cannot tell them apart has to check all of them -- which",
            "wastes exactly the time this was meant to save. Set",
            '"confirmed": true ONLY when substituting values from the report',
            "reproduces the reported wrong behaviour. Otherwise false.",
            "",
            'Reply with ONLY JSON, one entry per case:',
            '{"0": {"file": "path.py", "line": 29, "confirmed": true,',
            '       "why": "...", "fix": "..."}}',
            "",
        ]
        path = os.path.join(OUT, "hybrid2_prompt.txt")
        open(path, "w", encoding="utf-8").write("\n".join(head) + "\n".join(blocks))
        kb = os.path.getsize(path) / 1000
        pause("PASS 2 (which line)", path,
              os.path.join(OUT, "hybrid2_reply.json"),
              f"{kb:.0f} KB, ~{kb*1000/3.4:,.0f} tokens -- source for the "
              f"{TOPN} shortlisted functions only.")

    # ---------------- score -------------------------------------------
    p("\n  PASS 2")
    okf = okl = 0
    for c in rig.CASES:
        g = r2.get(str(c["id"])) or {}
        f_ok = str(g.get("file", "")).replace("\\", "/").endswith(c["file"])
        l_ok = f_ok and abs(int(g.get("line", -999)) - c["line"]) <= 1
        okf += f_ok
        okl += l_ok
        mark = "LINE" if l_ok else ("file" if f_ok else "miss")
        conf = "confirmed" if g.get("confirmed") else "unconfirmed"
        p(f"    {mark:>4}  {conf:>11}  {c['file']}::{c['qname']} (L{c['line']})"
          f"   model said {g.get('file','-')}:{g.get('line','-')}")
    n = len(rig.CASES)
    p(f"\n  correct FILE {okf}/{n}    correct LINE (+-1) {okl}/{n}")
    #: CALIBRATION. A tool that is right 85% of the time and says which 85% is
    #: useful; one that is right 85% and claims certainty is worse than
    #: useless, because every answer has to be checked anyway.
    cy = [c for c in rig.CASES if (r2.get(str(c["id"])) or {}).get("confirmed")]
    cn_ = [c for c in rig.CASES if not (r2.get(str(c["id"])) or {}).get("confirmed")]
    def acc(g):
        k = 0
        for c in g:
            x = r2.get(str(c["id"])) or {}
            if str(x.get("file", "")).replace("\\", "/").endswith(c["file"]) and \
               abs(int(x.get("line", -999)) - c["line"]) <= 1:
                k += 1
        return k
    if cy or cn_:
        p(f"  claimed CONFIRMED: {acc(cy)}/{len(cy)} correct"
          f"     claimed unconfirmed: {acc(cn_)}/{len(cn_)} correct")
    json.dump({"pass1": hit1, "file": okf, "line": okl},
              open(os.path.join(OUT, "hybrid_result.json"), "w"), indent=1)


if __name__ == "__main__":
    main()
