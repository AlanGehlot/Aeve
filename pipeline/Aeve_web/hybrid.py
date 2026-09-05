"""Local finds the haystack. A model reads the needles.

    local   generation          18k files -> ~60 functions      presence 100%
    local   compact graph       decisions only, ~2k tokens
    MODEL   pass 1              symptom + graph -> 10 suspects
    local   source of those 10, bounded
    MODEL   pass 2              10 at a time, deeper only where unconfirmed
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
#: ORDER MATTERS AND IT WAS BACKWARDS.
#:
#: Inserting each directory at position 0 in this order leaves the LAST one --
#: the parent of the project -- at the front of `sys.path`. There is a stale
#: `c2e_web.py` sitting there, so `import hybrid` before `import c2e_web` bound
#: the old module, and `polyglot_func_map` did not exist on it. The failure was
#: an AttributeError swallowed by a bare `except`, which is how it survived.
#: `insert(0, d)` skips a directory already on the path, so a parent that got
#: there first stays in front no matter what order this loop runs in. Move the
#: project's own directories to the front explicitly, and put the parent LAST
#: -- it exists for stragglers, not to win an import race.
for _d in (os.path.join(_H, "thinking"), _H):
    if os.path.isdir(_d):
        while _d in sys.path:
            sys.path.remove(_d)
        sys.path.insert(0, _d)
_parent = os.path.dirname(_H)
if os.path.isdir(_parent) and _parent not in sys.path:
    sys.path.append(_parent)

OUT = os.environ.get("RIG_OUT", "out")
os.makedirs(OUT, exist_ok=True)
TOPN = int(os.environ.get("HYBRID_TOPN", "10"))
POOLN = int(os.environ.get("HYBRID_POOL", "60"))
#: FOLD WHEN THE POOL IS BIG. Below this the map costs more than the territory.
FOLD_AT = int(os.environ.get("HYBRID_FOLD_AT", "80"))
FILES_KEEP = int(os.environ.get("HYBRID_FILES", "4"))
#: How many rounds of `TOPN` functions an unconfirmed case may have.
ROUNDS = int(os.environ.get("HYBRID_ROUNDS", "3"))


def p(*a):
    print(*a, flush=True)


class _Tee(io.StringIO):
    """Capture, and pass through to the real stdout unless silenced."""

    def __init__(self, out, quiet=False):
        super().__init__()
        self._out, self._quiet = out, quiet

    def write(self, s):
        if not self._quiet and self._out is not None:
            try:
                self._out.write(s)
                self._out.flush()
            except Exception:                                  # noqa: BLE001
                pass
        return super().write(s)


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


def func_source(root, key, cap=400):
    """The source of one candidate -- in any language, and for scopes that are
    not functions.

    THIS WAS THE LAST PYTHON-ONLY STAGE, and it failed silently. `ast.parse`
    raises on a C++ file, so the function returned an empty list and pass 2 was
    handed a header with NO SOURCE UNDER IT. Measured on a blind run: the model
    named a line for every case having never seen one, and answered `:1` for
    half of them. It also only ever matched `FunctionDef`, so a module-level
    binding -- newly reachable as a candidate -- rendered empty for the same
    reason.

    `polyglot_func_map` already answers "which scope owns this line" for every
    language and for module-level code. Inverting it gives the span.
    """
    rel, fn = key.split("::", 1)
    path = os.path.join(root, *rel.split("/"))
    try:
        src = open(path, encoding="utf-8", errors="replace").read().splitlines()
    except OSError:
        return []
    import ast
    try:
        tree = ast.parse("\n".join(src))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                    and node.name == fn:
                #: exact end line when Python can give one
                lo = node.lineno - 1
                hi = min(len(src), getattr(node, "end_lineno", lo + cap))
                return [(i + 1, src[i]) for i in range(lo, min(hi, lo + cap))]
    except SyntaxError:
        pass
    try:
        import c2e_web
        fm = c2e_web.polyglot_func_map(src, path)
    except Exception:                                          # noqa: BLE001
        return []
    owned = sorted(i for i, name in fm.items() if name == fn)
    if not owned:
        return []
    lo, hi = owned[0], owned[-1] + 1
    #: A `<module>` scope can be the whole file. Cap it, but keep the DECISION
    #: lines rather than the first `cap` lines of imports -- a bug in a table
    #: of templates is never in its first forty entries by luck.
    if hi - lo > cap:
        keep = [i for i in owned if src[i].strip()][:cap]
        return [(i + 1, src[i]) for i in keep]
    return [(i + 1, src[i]) for i in range(lo, min(hi, lo + cap))]


def _pass2_head(rnd):
    h = [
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
    ]
    if rnd:
        #: SAY WHY THEY ARE BACK. Without this the model re-reads a case it
        #: already answered and re-answers it the same way; the point of the
        #: round is that the earlier candidates were NOT the answer.
        h[0:1] = [
            "Another look at the cases you could not prove.",
            "",
            "These are DIFFERENT functions from the ones you already read --",
            "the next slice of the local search's order. Your earlier answer",
            "for each of these was not confirmed, so treat it as wrong and",
            "start from the report again. If nothing here is better, say so",
            "and leave confirmed false.",
        ]
    h += [
        'Reply with ONLY JSON, one entry per case:',
        '{"0": {"file": "path.py", "line": 29, "confirmed": true,',
        '       "why": "...", "fix": "..."}}',
        "",
    ]
    return h


def main():
    import rig, best_cn, cpg, linker, web_locator as WL
    web = WL._web(rig.ROOT)
    #: THE LINKER IS NOT INSTANT AND IT WAS INVISIBLE.
    #:
    #: `verbose=False` silenced the only thing that said it was running, and
    #: it is an AST parse of every parsable file in the corpus. Its disk cache
    #: is keyed on the corpus ROOT and per-file mtimes, so a harness that
    #: checks out a fresh worktree per case NEVER hits it -- the parse is paid
    #: in full, every case, with nothing on stdout to say so.
    WL._stage("linker (AST parse of every file)")
    L = linker.build(rig.ROOT, verbose=False)
    WL._stage(None)
    p(f"  corpus {rig.ROOT}   {len(rig.CASES)} cases")

    #: CACHE THE LOCAL PASS. The pipeline is re-run after every model call, and
    #: recomputing the ranking over 2.8M lines each time was most of a 43-minute
    #: wall clock -- none of it reasoning.
    lc = os.path.join(OUT, "local_cache.json")
    d = None
    if os.path.isfile(lc):
        try:
            d = json.load(open(lc))
            p("  local phase 1: reusing cached ranking")
        except Exception:                                      # noqa: BLE001
            d = None
    if d is None:
        #: TEE, DO NOT SWALLOW.
        #:
        #: This was `redirect_stdout(io.StringIO())` and the buffer was thrown
        #: away -- so `rig.run`, which is the entire local phase and the only
        #: thing running for minutes at a time, printed into a hole. Its own
        #: progress, the ConceptNet load, the per-stage timing: all captured
        #: and discarded, which is why a slow case is indistinguishable from a
        #: hung one.
        #:
        #: The redirect existed to keep the prompt output clean, so the tee
        #: keeps the buffer AND writes through. AEVE_QUIET=1 restores the old
        #: silence.
        b = _Tee(sys.__stdout__,
                 quiet=os.environ.get("AEVE_QUIET", "") in ("1", "yes"))
        with contextlib.redirect_stdout(b):
            d = rig.run("local", **best_cn.BEST)
        json.dump({k: v for k, v in d.items()
                   if k in ("ranks", "orders", "presence", "funcs")},
                  open(lc, "w"))
    ranks, orders = d["ranks"], d["orders"]
    #: `d["presence"]`, NOT a recount over `ranks`.
    #:
    #: `rig` stores a MISS as `len(keys) + 1`, never 0 -- so
    #: `sum(1 for r in ranks if r > 0)` counts every case,
    #: including the ones that found nothing, and this line has
    #: been printing N/N regardless of the result. Worse, an
    #: EMPTY pool makes that sentinel 1, so a total miss reads as
    #: rank 1. `rig` already computes the real count with
    #: `present += bool(r)`; use it.
    pres = d.get("presence")
    if pres is None:
        pres = sum(1 for r, o in zip(ranks, orders) if 0 < r <= len(o))
    p(f"  local phase 1: presence {pres}/{len(ranks)}   median pool {d['funcs']}")

    odd = {}
    for (sc, w, o, why, fi, li, nh) in (rig.STATE.get("_rows") or []):
        pass

    pools = {c["id"]: [(k, n + 1) for n, k in enumerate(keys)]
             for c, keys in zip(rig.CASES, orders)}
    big = [i for i, pl in pools.items() if len(pl) > FOLD_AT]

    # ---------------- pass 0: the map, only when the pool is big -------
    chosen = {}
    seen_of = {}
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
            #: THE FOLD REORDERS. IT DOES NOT REMOVE.
            #:
            #: The first version kept ONLY the <=4 files the model picked, and
            #: on ha_core that deleted the answer in 8 of 14 folded cases --
            #: right component every time, wrong four files, target gone before
            #: any reasoning happened. Presence fell 20/20 -> 12/20 at this
            #: stage and nothing downstream could recover it.
            #:
            #: A gate is fatal, a bonus is not. So the model's choice PROMOTES
            #: its files to the front and everything else follows in local rank
            #: order. The budget is unchanged -- still POOLN functions -- but
            #: the floor is now whatever local retrieval achieved.
            want = {str(f).replace("\\", "/") for f in chosen.get(i, [])}
            def _picked(k):
                rel = k.split("::", 1)[0]
                return any(rel.endswith(f) or f.endswith(rel) for f in want)
            head = [(k, r) for k, r in pools[i] if _picked(k)]
            tail = [(k, r) for k, r in pools[i] if not _picked(k)]
            pools[i] = head + tail
            keptn.append(len(head))
        p(f"  PASS 0  {len(big)} pools reordered; the model's files promoted "
          f"(median {sorted(keptn)[len(keptn)//2]} functions to the front). "
          f"Nothing dropped.")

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

    # ---------------- pass 2, in rounds -------------------------------
    #: DEEPEN ONLY WHERE IT FAILED.
    #:
    #: Widening pass 2 from 10 functions to 20 buys one case back and costs
    #: 3.5k tokens on EVERY case -- including the seventeen that were already
    #: right and gain nothing. That is the wrong shape: the extra reading is
    #: needed by the few cases the shortlist missed, and the bill is being sent
    #: to all of them.
    #:
    #:      PASS2_N  10   answer present 17/20   ~2,955 tokens/case
    #:      PASS2_N  20   answer present 18/20   ~6,460 tokens/case
    #:      PASS2_N  40   answer present 18/20   ~10,985 tokens/case
    #:
    #: So run it in rounds of `TOPN`. A case that comes back CONFIRMED -- the
    #: model substituted the report's own numbers and reproduced the wrong
    #: behaviour -- is finished and never read again. A case that comes back
    #: unconfirmed gets the next slice of the local order, and only that case
    #: pays for it.
    #:
    #: THE CONFIRMED FLAG IS LOAD-BEARING HERE, and it earned it: measured on
    #: L2D it was right 15/17 when it said yes and 1/3 when it said no. It is
    #: the only signal available at runtime that separates "found it" from
    #: "picked something" -- the rank of the true answer is a label, and a tool
    #: that needed the label would have nothing to run on.
    #:
    #: WORST CASE IS THE OLD COST, NOT MORE. A round reads `TOPN` functions
    #: that the previous rounds did not, so `ROUNDS` rounds on one case is the
    #: same reading as a single `ROUNDS * TOPN` pass -- and every case that
    #: confirms early stops paying at its own round.
    r2, done, spent = {}, set(), 0
    for rnd in range(ROUNDS):
        active = [c for c in rig.CASES if c["id"] not in done]
        if not active:
            break
        lo, hi = rnd * TOPN, (rnd + 1) * TOPN
        shown = {}
        for c in active:
            i = c["id"]
            #: PASS 1 REORDERS. IT DOES NOT REMOVE. (Same law as the fold.)
            #: Round 0 is the model's own shortlist; later rounds walk the
            #: local order behind it, skipping anything already read.
            got = (r1.get(str(i)) or [])[:TOPN] if rnd == 0 else []
            seen = set(seen_of.get(i, ()))
            got = [k for k in got if k not in seen]
            for k, _r in pools[i]:
                if len(got) >= TOPN:
                    break
                if k not in seen and k not in got:
                    got.append(k)
            shown[i] = got
            seen_of.setdefault(i, set()).update(got)
        if not any(shown.values()):
            break
        tag = "" if rnd == 0 else f"r{rnd + 1}"
        rp = os.path.join(OUT, f"hybrid2{tag}_reply.json")
        rr = read_reply(rp)
        if rr is None:
            blocks = []
            for c in active:
                i = c["id"]
                blocks.append(f"{'='*64}\nCASE {i}\nREPORT: {rig.SYMP[i]}\n")
                for k in shown[i]:
                    blocks.append(f"\n--- {k}")
                    for ln, text in func_source(rig.ROOT, k):
                        blocks.append(f"{ln:>5}  {text}")
                blocks.append("")
            head = _pass2_head(rnd)
            path = os.path.join(OUT, f"hybrid2{tag}_prompt.txt")
            open(path, "w", encoding="utf-8").write("\n".join(head) + "\n".join(blocks))
            kb = os.path.getsize(path) / 1000
            pause(f"PASS 2 round {rnd + 1} (which line)", path, rp,
                  f"{kb:.0f} KB, ~{kb*1000/3.4:,.0f} tokens for "
                  f"{len(active)} unfinished case(s).")
        spent += os.path.getsize(os.path.join(OUT, f"hybrid2{tag}_prompt.txt"))
        for k, v in rr.items():
            #: A LATER ROUND ONLY REPLACES AN UNCONFIRMED ANSWER. Nothing that
            #: was confirmed is ever revisited, so a round can add certainty
            #: but can never talk the pipeline out of it.
            if int(k) in done:
                continue
            r2[k] = v
            if (v or {}).get("confirmed"):
                done.add(int(k))
        p(f"  PASS 2 round {rnd + 1}: {len(active)} case(s) read, "
          f"{len(done)} confirmed so far")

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
