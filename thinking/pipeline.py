"""The whole run, with PAUSES where a model is needed.

Neither of the two model steps can run in Claude's sandbox: the egress blocks
every model API. So instead of routing around it, the pipeline stops, writes a
prompt to a file, and tells you where to paste the answer. Re-run and it picks
up from there. Nothing is recomputed that already has an answer on disk.

    python pipeline.py

    STAGE 1  vocabulary   out/vocab_prompt.txt   -> out/vocab_reply.json
    STAGE 2  ranking      (no model)
    STAGE 3  rerank       out/rerank_prompt.txt  -> out/rerank_reply.json
    STAGE 4  scoring      (no model)

Point it at a corpus with environment variables -- the CONSTANTS never change,
which is the whole point of a transfer test:

    set RIG_ROOT=D:\\ha_core
    set RIG_CASES=ha\\cases.json
    set RIG_LLM=out\\vocab_reply.json
    python pipeline.py
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import statistics
import sys

OUT = os.environ.get("RIG_OUT", "out")
os.makedirs(OUT, exist_ok=True)


def p(*a):
    print(*a, flush=True)


def _read_reply(path, n_expected):
    """Accept what a chat window actually gives you: raw JSON, or JSON inside
    ```json fences, or with a sentence in front of it."""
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
        d = json.loads(t)
    except json.JSONDecodeError as e:
        raise SystemExit(f"\n  {path} is not valid JSON ({e}).\n"
                         f"  Paste just the JSON object, or leave the ``` fences on.\n")
    if len(d) < n_expected:
        p(f"  !! {path} has {len(d)} of {n_expected} entries -- "
          f"missing cases will simply get no expansion.")
    return d


def pause(stage, prompt_path, reply_path, note):
    p("\n" + "=" * 72)
    p(f"  PAUSED at {stage}")
    p("=" * 72)
    p(f"  1. open   {os.path.abspath(prompt_path)}")
    p(f"  2. paste the whole file into the model")
    p(f"  3. save its reply to   {os.path.abspath(reply_path)}")
    p(f"  4. re-run:  python pipeline.py")
    p(f"\n  {note}\n")
    sys.exit(0)


# ---------------------------------------------------------------- stage 1
STOP = set("""the and for that this with are was not you your from have has had
but all can any its it's their they them then than when what which who how why
one two use used using will would should could may might must into out off over
under more most some such only other same each per via etc set get make made new
old first last next both very just also about above below after before here
there where while does did done doing being been because i'm i've don't won't
it's that's can't aren't isn't didn't doesn't couldn't shouldn't wouldn't
anymore even though every time still now again back thing things something
anything nothing really actually""".split())


def unbridged(web, rig, words, only):
    """The report words with NO route into this code, at all.

    A word is bridged if the repo speaks it, speaks a piece of it, speaks its
    stem, or if WordNet/ConceptNet reach something the repo speaks. Anything
    left has contributed nothing and cannot be recovered by any weighting
    downstream -- those are the only words worth spending a model call on.
    """
    inside = web.scope_idents(only) if only else None
    out = []
    for w in words:
        w = w.lower().strip(".,!?'\"")
        if len(w) < 4 or w in STOP or not w.isalpha():
            continue
        st = rig.STEM(w)
        hit = False
        for cand in (w, st):
            if cand in web.vocab or cand in web.whole:
                hit = True
                break
        if not hit:
            try:
                b = web.bridge(w, 8)
            except Exception:                                  # noqa: BLE001
                b = {}
            hit = bool(b)
        if not hit and inside:
            hit = any(st == rig.STEM(t) for t in inside if t.isalpha())
        if not hit:
            out.append(w)
    return out


def scope_paths(web, root, only, cap=120):
    """The file and folder NAMES in scope -- names only, never contents."""
    if not only:
        return []
    rels = sorted({os.path.relpath(web.files[fi], root).replace(os.sep, "/")
                   for fi in only})
    return rels[:cap]


def scoped_idents(web, only, cap=400):
    """The identifiers a model should be shown for ONE report.

    Not the whole project. `only` is the file set phase 1 will actually search,
    and nothing outside it can become a candidate -- so the rest is cost with
    no upside. On ha_core the whole-project list is six figures; the gated
    scope is a few hundred.

    Two filters on top:
      * an identifier in more than half the scoped files cannot tell them
        apart, so it cannot help a model choose either;
      * a hard cap, because a gate that leaves thousands of names has failed
        and should be visible as a warning rather than a huge bill.
    """
    if not only:
        ids = {t for t in web.vocab if t.replace("_", "").isalpha() and len(t) > 2}
        return sorted(ids)[:cap], len(ids)
    #: ONE PASS OVER THE CORPUS, NOT ONE PER REPORT.
    #:
    #: This used to walk every line for each of the 20 reports. On L2D that is
    #: 20 x 3k lines and invisible; on ha_core it is 20 x millions and the
    #: stage never finishes. The file -> tokens map is built once and cached on
    #: the web object.
    ft = getattr(web, "_pipeline_ftok", None)
    if ft is None:
        ft = {}
        for fi, li, seq in web.lines:
            s = ft.get(fi)
            if s is None:
                s = ft[fi] = set()
            for t in seq:
                if len(t) > 2 and t.replace("_", "").isalpha():
                    s.add(t)
        web._pipeline_ftok = ft
    nf = len(only)
    seen = {}
    for fi in only:
        for t in ft.get(fi, ()):
            seen.setdefault(t, 0)
            seen[t] += 1
    total = len(seen)
    keep = [t for t, n in seen.items() if n <= max(1, nf * 0.5)]
    return sorted(keep)[:cap], total


MODE = "scoped"


def stage1_vocab(rig, web, c2e_web, scopes):
    global MODE
    reply = os.path.join(OUT, "vocab_reply.json")
    have = _read_reply(reply, len(rig.CASES))
    if have is not None:
        p(f"  stage 1  vocabulary: {sum(len(v) for v in have.values())} identifiers "
          f"from {reply}")
        return have
    import re as _re
    W = _re.compile(r"[A-Za-z']{3,}")
    per = {}
    for c, only in zip(rig.CASES, scopes):
        raw = W.findall(rig.SYMP[c["id"]])
        dead = set(unbridged(web, rig, raw, only))
        #: ASK ABOUT EVERY CONTENT WORD, NOT ONLY THE DEAD ONES.
        #:
        #: Measured: 14 of 20 L2D reports have no dead word at all, yet the
        #: model's biggest wins were on two of them. `index` and `circular`
        #: both FIND something -- they just find the wrong things, because a
        #: buffer offset and a graph cycle are software senses no dictionary
        #: carries. "Found nothing" is a useful priority flag, not a filter.
        content = []
        for w in raw:
            w = w.lower().strip(".,!?'\"")
            if len(w) >= 4 and w.isalpha() and w not in STOP and w not in content:
                content.append(w)
        ids, total = scoped_idents(web, only)
        per[c["id"]] = (content, dead, scope_paths(web, rig.ROOT, only),
                        len(only) if only else len(web.files), ids, total)
    scoped_cost = sum(len(", ".join(v[4])) for v in per.values())
    allids = sorted({t for t in web.vocab
                     if t.replace("_", "").isalpha() and len(t) > 2})
    MODE = "scoped" if scoped_cost < len(", ".join(allids)) else "global"
    lines = [
        "You are mapping bug reports onto a project's own vocabulary.",
        "",
        "You cannot see the code and you are not trying to locate anything.",
        "The task is translation: a user describes a symptom in ordinary",
        "English, and the code uses its own names. Which identifiers is each",
        "report about?",
        "",
        "WHY THIS IS NOT REDUNDANT. Spelling, stems and dictionary synonyms",
        "have already been tried. What they cannot do is the software sense of",
        "a word: a game *bot* is an AI-controlled player, a program that",
        "*hangs* is in a loop that never terminates, a *circular import* is a",
        "cycle in a graph. WordNet offers botfly larva; ConceptNet offers",
        "robot, botnet, larva. Neither is a commonsense fact, and that is the",
        "gap you are filling.",
        "",
        "You are given the report, its content words, the FILE AND FOLDER",
        "NAMES in scope, and the project's IDENTIFIERS -- names only, never any",
        "code or file contents.",
        "",
        "RETURN REAL IDENTIFIERS WHERE YOU RECOGNISE THEM. Measured: asking for",
        "concepts alone (`cycle`, `graph`, `dag`) recovered nothing, because a",
        "project that calls it `strongconnect` and `lowlinks` speaks none of",
        "those words. Recognising Tarjan's algorithm in the names it is",
        "actually written under is the whole value here. Where you recognise",
        "an algorithm, a protocol or an idiom, name its identifiers.",
        "",
        "A word under FAILED TO LINK reached nothing at all -- no identifier,",
        "no piece of one, no synonym this project speaks. Those are the point",
        "of this call: the chain has no answer for them and cannot get one.",
        "Answer those first and most carefully.",
        "",
        "The other words did match something, but a match can still be the",
        "wrong sense -- a buffer *index* is not a book index -- so give them",
        "too where the programming sense differs. Names you supply that the",
        "chain already found are discarded, so there is no cost to including",
        "them and no benefit to padding.",
        "",
        "Rules:",
        "  - return only identifiers that appear VERBATIM in the lists given",
        "  - at most 12 per report, most confident first",
        "  - prefer a genuine meaning match over a shared substring; plain",
        "    string matching is already done elsewhere and adds nothing here",
        "  - a short honest list beats a padded one; [] is a fine answer",
        "",
        'Reply with ONLY a JSON object: {"0": ["ident", ...], "1": [...], ...}',
        "",
    ]
    for c in rig.CASES:
        i = c["id"]
        ws, dead, paths, nfiles, ids, total = per[i]
        lines.append("=" * 60)
        lines.append(f"REPORT {i}: {rig.SYMP[i]}")
        if dead:
            lines.append(f"  >> FAILED TO LINK -- nothing in this project was "
                         f"reached from these: {', '.join(sorted(dead))}")
        rest = [w for w in ws if w not in dead]
        lines.append(f"  other words in the report: {', '.join(rest) or '(none)'}")
        lines.append(f"  FILES IN SCOPE ({nfiles}):")
        for q in paths:
            lines.append(f"    {q}")
        if MODE == "scoped":
            lines.append(f"  IDENTIFIERS IN SCOPE ({len(ids)} of {total}):")
            lines.append("    " + ", ".join(ids))
        lines.append("")
    if MODE == "global":
        #: ONE SHARED LIST WHEN THE PROJECT IS SMALL ENOUGH.
        #:
        #: The two encodings carry the same information. Per-report scoping is
        #: the right shape for a large repo -- ha_core's whole vocabulary is
        #: six figures -- but on a small project the same names repeat in every
        #: report's list and the shared one is a third the size. Pick whichever
        #: is smaller; nothing about the task changes.
        allids = sorted({t for t in web.vocab
                         if t.replace("_", "").isalpha() and len(t) > 2})
        lines += ["=" * 60, f"ALL IDENTIFIERS IN THE PROJECT ({len(allids)})",
                  "=" * 60, ", ".join(allids)]
    path = os.path.join(OUT, "vocab_prompt.txt")
    open(path, "w", encoding="utf-8").write("\n".join(lines))
    kb = os.path.getsize(path) / 1000
    #: A HARD CEILING, BECAUSE THE FAILURE MODE IS EXPENSIVE AND SILENT.
    #:
    #: The first version of this dumped every identifier in the project and
    #: produced a 200,000-line prompt on ha_core. Scoping fixes the normal
    #: case, but a report whose directory gate did not narrow still drags the
    #: whole repo in. Refuse to write that: an oversized prompt is a phase-1
    #: gate problem, and it should be read as one, not paid for.
    #: THE SIZE IS NOW BOUNDED BY THE CAP, SO SIZE IS THE WRONG ALARM.
    #:
    #: 20 reports x 400 identifiers cannot exceed ~112 KB whatever the corpus.
    #: What the cap hides is the thing worth knowing: a report whose gate did
    #: not narrow gets an arbitrary alphabetical 400 out of tens of thousands,
    #: which is cheap and useless. Report the scope BEFORE capping, because
    #: that is the number that says whether phase 1 did its job.
    budget = float(os.environ.get("RIG_PROMPT_KB", 250))
    wide = sorted(((v[5], i) for i, v in per.items()), reverse=True)
    bad = [(t, i) for t, i in wide if t > 5000]
    if bad:
        p(f"  !! {len(bad)} of {len(per)} reports have a scope of >5,000 "
          f"identifiers before capping:")
        for t, i in bad[:8]:
            p(f"       case {i}: {t:,} identifiers in scope")
        p(f"     Their lists are a capped alphabetical slice and will not help.")
        p(f"     This is the DIRECTORY GATE failing for those reports, not the")
        p(f"     prompt -- fix the gate, do not raise the cap.")
    if kb > budget:
        raise SystemExit(
            f"\n  REFUSING to write a {kb:,.0f} KB prompt (budget {budget:.0f} KB).\n"
            f"  Raise RIG_PROMPT_KB deliberately if that is really intended.\n")
    nw = [len(v[0]) for v in per.values()]
    nd = sum(len(v[1]) for v in per.values())
    pause("STAGE 1 (vocabulary)", path, reply,
          f"{kb:.0f} KB, roughly {kb*1000/3.4:,.0f} tokens for all "
          f"{len(rig.CASES)} reports -- {sum(nw)} content words "
          f"(median {statistics.median(nw):.0f} per report, {nd} of them "
          f"marked * as finding nothing), plus file names in scope. "
          f"mode={MODE}. Identifiers per report: median "
          f"{statistics.median([len(v[4]) for v in per.values()]):.0f}, "
          f"max {max(len(v[4]) for v in per.values())}; scope before capping: "
          f"median {statistics.median([v[5] for v in per.values()]):.0f}, "
          f"max {max(v[5] for v in per.values()):,}.")


# ---------------------------------------------------------------- stage 3
def stage3_rerank(rig, order, n=50):
    reply = os.path.join(OUT, "rerank_reply.json")
    have = _read_reply(reply, len(rig.CASES))
    if have is not None:
        p(f"  stage 3  rerank: {reply}")
        return have
    lines = [
        "For each bug report below you are given candidate functions from the",
        "project, as file::function, already ordered by a lexical ranker.",
        "Reorder each list so the function most likely to contain the bug is",
        "first. You may only reorder the strings given -- do not invent names,",
        "do not alter spelling.",
        "",
        'Reply with ONLY a JSON object: {"0": ["file::func", ...], ...}',
        "Return at most 10 per report.",
        "",
    ]
    for c in rig.CASES:
        i = c["id"]
        lines.append("=" * 60)
        lines.append(f"REPORT {i}: {rig.SYMP[i]}")
        lines.append("CANDIDATES:")
        lines += [f"  {k}" for k in order.get(i, [])[:n]]
        lines.append("")
    path = os.path.join(OUT, "rerank_prompt.txt")
    open(path, "w", encoding="utf-8").write("\n".join(lines))
    kb = os.path.getsize(path) / 1000
    pause("STAGE 3 (rerank)", path, reply,
          f"{kb:.0f} KB, roughly {kb*1000/3.4:,.0f} tokens for all "
          f"{len(rig.CASES)} reports. This step can only REORDER what stage 2 "
          f"found -- if the answer is not in a list, no model can fix it.")


# ---------------------------------------------------------------- scoring
def score(label, ranks, pool=None):
    """Rank alone is not comparable across corpora -- a rank of 32 in a pool of
    900 is a better result than 4 in a pool of 60. Report both."""
    n = len(ranks)
    pres = sum(1 for r in ranks if r > 0)
    rr = [r if r > 0 else 10 ** 6 for r in ranks]
    frac = f"   pool {pool:5.0f}  top {statistics.median(rr)/pool*100:5.2f}%" if pool else ""
    p(f"  {label:26s} presence {pres}/{n}   median {statistics.median(rr):5.1f}{frac}"
      f"   mean {statistics.mean([x for x in rr if x < 10**6] or [0]):6.2f}"
      f"   top1 {sum(1 for r in rr if r<=1):2d}"
      f"   top5 {sum(1 for r in rr if r<=5):2d}"
      f"   top10 {sum(1 for r in rr if r<=10):2d}"
      f"   top20 {sum(1 for r in rr if r<=20):2d}")


def main():
    #: BOTH DIRECTORIES. `rig`, `linker` and `web_locator` live beside this
    #: file; `c2e_web` lives one level up in the repo root. Running from either
    #: place has to work, because getting it wrong fails deep inside an import
    #: with a message about the wrong module.
    here = os.path.dirname(os.path.abspath(__file__))
    for d in (os.path.join(here, "thinking"), here, os.path.dirname(here)):
        if os.path.isdir(d) and d not in sys.path:
            sys.path.insert(0, d)
    import rig, best, c2e_web, web_locator as WL

    #: SAY WHICH CORPUS, LOUDLY, BEFORE ANY WORK.
    #:
    #: PowerShell's `set` is an alias for Set-Variable and does NOT create an
    #: environment variable, so `set RIG_ROOT=...` leaves this pointing at the
    #: default corpus and the run looks like a transfer test while measuring
    #: nothing of the kind. Use:  $env:RIG_ROOT = "D:\ha_core"
    p("=" * 72)
    p(f"  corpus   {rig.ROOT}")
    p(f"  cases    {os.path.abspath(rig._CASES)}  ({len(rig.CASES)} cases)")
    p(f"  output   {os.path.abspath(OUT)}")
    p("=" * 72)
    if not os.path.isdir(rig.ROOT):
        raise SystemExit(f"\n  corpus not found: {rig.ROOT}\n"
                         f"  In PowerShell set it with:  $env:RIG_ROOT = \"D:\\ha_core\"\n"
                         f"  (`set` does not work in PowerShell -- it is Set-Variable.)\n")
    miss = [c for c in rig.CASES
            if not os.path.isfile(os.path.join(rig.ROOT, *c["file"].split("/")))]
    if miss:
        p(f"  !! {len(miss)} of {len(rig.CASES)} case files do not exist under "
          f"{rig.ROOT} -- e.g. {miss[0]['file']}")
        p(f"     Wrong corpus, or the tarball was unpacked one level too deep.")
        if len(miss) == len(rig.CASES):
            raise SystemExit("  refusing to run: no case file resolves.\n")
    web = WL._web(rig.ROOT)

    #: LEXICAL FIRST. The model steps need to know what each report's SCOPE is,
    #: and the scope is decided by the lexical pass -- so it runs first, on its
    #: own, and doubles as the baseline every later stage is measured against.
    p("\n  stage 1  lexical ranking (no model)")
    base = {k: v for k, v in best.BEST.items() if k != "llm_w"}
    b = io.StringIO()
    with contextlib.redirect_stdout(b):
        d0 = rig.run("lexical", **base)
    score("lexical only", d0["ranks"], d0.get("funcs"))
    scopes = d0.get("scopes") or [None] * len(rig.CASES)

    llm = stage1_vocab(rig, web, c2e_web, scopes)
    json.dump(llm, open(os.path.join(OUT, "vocab_reply.json"), "w"), indent=1)
    rig.LLM = {str(k): v for k, v in llm.items()}

    p("\n  stage 2  ranking with the model's vocabulary")
    b = io.StringIO()
    with contextlib.redirect_stdout(b):
        d = rig.run("full", **best.BEST)
    order = {c["id"]: keys for c, keys in zip(rig.CASES, d.get("orders", []))}
    score("+ vocabulary", d["ranks"], d.get("funcs"))

    rr = stage3_rerank(rig, order)
    ranks2 = []
    for c in rig.CASES:
        want = f'{c["file"]}::{c["qname"]}'
        lst = rr.get(str(c["id"])) or rr.get(c["id"]) or []
        ranks2.append(lst.index(want) + 1 if want in lst else 0)
    p("")
    score("stage 4 (after rerank)", ranks2, d.get("funcs"))
    json.dump({"lexical_only": d0["ranks"], "with_vocab": d["ranks"],
               "reranked": ranks2},
              open(os.path.join(OUT, "result.json"), "w"), indent=1)
    p(f"\n  wrote {os.path.join(OUT, 'result.json')}")


if __name__ == "__main__":
    main()
