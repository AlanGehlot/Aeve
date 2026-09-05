"""STAGE 0'S MODEL CALL -- the vocabulary bridge, made earned instead of static.

WHY THE MODEL BELONGS HERE AT ALL. Generation is where the information is
manufactured: a report in English becomes a set of identifiers this repository
actually spells. Every later stage only reorders what generation produced, so a
word that lands NOTHING here is not recoverable downstream by any amount of
reasoning -- it is a hole in the input to passes 0, 1 and 2 alike.

WHAT IT IS ASKED, AND WHAT IT IS NOT. It is shown the report, the words the
local chain failed to land, and the identifier list of the SCOPE phase 1 will
search. It is not shown paths, structure, ranks or source. It answers one
question -- "which of these names is the report talking about" -- which is a
translation question, and the one thing morphology, WordNet and ConceptNet
cannot do: `bot -> ai`, `hangs forever -> eof`, `circular imports -> lowlinks`.

  THIS IS THE COST LAW, NOT AN EXCEPTION TO IT. The identifier list is
  O(scope), not O(codebase): the `dirs` gate has already run, so on ha_core the
  list is a few hundred names, not eighteen thousand files.

EVERY CASE, WITH THE DEAD WORDS AS A HINT. The first version asked only about
words that landed NOTHING, on the theory that anything else was already
answered. Measured, that theory is false:

    per-case rank      none    dead-words-only    whole-report
    case 1               12          12                 8
    case 9               54          55                24
    case 10             113         115                43
    case 13              10          11                10
    t10                  14          14                17

Cases 1, 9, 10 and 13 have NO dead words -- every word of those reports landed
something -- and they are exactly the cases the bridge helps most. A word can
land the wrong thing as easily as nothing, and `hangs forever` landing `hang`
is not a hole the dead-word test can see. So every case is asked, and the words
that landed nothing are passed as a HINT rather than as the question.

WHAT KEEPS IT FROM OVERRUNNING THE CHAIN is admission, not selection: the reply
goes in under `llm_fill_only`, so it can add names nothing else reached and can
never overwrite a name something else did.

A HOLE IS THE ONLY THING IT CAN FILL. If the reply is missing, malformed, or
empty, generation runs exactly as it does today. A gate is fatal, a bonus is
not, and this is a bonus.

    python bridge.py            # -> out/stage0_prompt.txt, then waits
    python bridge.py            # after writing out/stage0_reply.json
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sys

_H = os.path.dirname(os.path.abspath(__file__))
for _d in (os.path.join(_H, "thinking"), _H):
    if os.path.isdir(_d) and _d not in sys.path:
        sys.path.insert(0, _d)

OUT = os.environ.get("RIG_OUT", "out")
MAX_IDENTS = int(os.environ.get("BRIDGE_IDENTS", "300"))
MIN_LEN = 3
_WEB = []
NO_DEAD = "(none -- every word matched something, right or wrong)"


#: NO STOPWORD LIST.
#:
#: `they`, `basically`, `something` come out of this as dead words and are sent
#: to the model, which correctly returns nothing for them. A hardcoded English
#: stoplist would remove them at a cost of about one token each -- and would be
#: the one hardcoded, monolingual thing in a pipeline whose whole vocabulary is
#: extracted. The filter is structural only: long enough, and alphabetic.


def collect():
    """-> {case id: {"report": str, "dead": [word], "idents": [name]}}

    Runs the local pass once with the model bridge OFF and records, per case,
    the scope it searched and which query words reached nothing inside it.
    Every case with a scope is returned; `dead` may be empty.
    """
    import rig, best_cn, c2e_web

    rec = {}
    orig = c2e_web.Web.land_english          # rig's wrapper, already installed
    raw = rig._ORIG_LE                       # the engine's, no seam/llm/cn

    def spy(self, words, only=None, **kw):
        out = orig(self, words, only=only, **kw)
        i = rig.STATE.get("_case")
        if i is None:
            return out
        e = rec.setdefault(i, {"dead": {}, "idents": set()})
        inside = self.scope_idents(only) if only else None
        #: NAMES, NOT SYNTAX. `!=`, `{`, `->` are in the token vocabulary
        #: because the ranker scores them; they are not things a report can be
        #: about. The filter is structural -- a name starts with a letter or an
        #: underscore -- so it does not encode any one language's keywords.
        e["idents"] |= {x for x in (inside or ())
                        if len(x) > 2 and re.match(r"^[A-Za-z_]", x)}
        for w in words:
            w = str(w).lower()
            if len(w) < MIN_LEN or not w.isalpha():
                continue
            if w in e["dead"]:
                continue
            #: LAND IT ALONE. The question is not whether the query as a whole
            #: reached something -- it is whether THIS word did.
            with contextlib.redirect_stdout(io.StringIO()):
                solo = raw(self, [w], only=only)
            if not solo:
                e["dead"][w] = True
        return out

    c2e_web.Web.land_english = spy
    try:
        knobs = dict(best_cn.BEST)
        knobs["llm_w"] = 0.0                 #: measure the hole, not the patch
        with contextlib.redirect_stdout(io.StringIO()):
            rig.run("bridge", **knobs)
    finally:
        c2e_web.Web.land_english = orig

    space = web = None
    if os.environ.get("BRIDGE_TOPIC", "1") != "0":
        try:
            import meaning
            with contextlib.redirect_stdout(io.StringIO()):
                import web_locator as WL
                web = WL._web(rig.ROOT)
                space = meaning.build_cached(web, rig.ROOT, verbose=False)
        except Exception as ex:                                # noqa: BLE001
            print(f"  !! topic ordering off ({ex}); trimming by length")
    _WEB.append(web)
    out = {}
    for c in rig.CASES:
        i = c["id"]
        e = rec.get(i)
        if not e or not e["idents"]:
            continue
        ids = sorted(e["idents"])
        if len(ids) > MAX_IDENTS:
            #: TRIM BY TOPIC, NOT BY ALPHABET.
            #:
            #: The scope can hold thousands of names and the list is the whole
            #: cost of this stage. Order them by distributional closeness to
            #: the report -- the random-indexing space already built for the
            #: ranker -- so what survives the cap is the part of the scope the
            #: report is plausibly about. The dead words themselves are not in
            #: the space (that is what dead means), so the REPORT is the query.
            ids = _by_topic(ids, rig.SYMP[i], space, web)[:MAX_IDENTS]
        out[i] = {"report": rig.SYMP[i], "dead": sorted(e["dead"]), "idents": ids}
    return out


_DF = {}


def _idf(web):
    """Document frequency over the corpus's own lines, computed once.

    WITHOUT THIS THE ORDERING IS NOISE. `picked 2 humans and 2 bots in the menu`
    has exactly three words the distributional space knows -- `and`, `in`,
    `with` -- so the report's direction was the direction of English filler,
    and the 300 names that survived the cap were whatever happened to be near
    it. A word's weight has to be how much it narrows the corpus, and that is a
    property of the corpus, not a list someone typed.
    """
    if not _DF:
        import math
        df = {}
        n = 0
        for ln in web.lines:
            n += 1
            for w in set(re.findall(r"[A-Za-z_]+", str(ln).lower())):
                df[w] = df.get(w, 0) + 1
        _DF["n"] = max(n, 1)
        _DF["df"] = df
        _DF["fn"] = lambda w: math.log(_DF["n"] / (1.0 + _DF["df"].get(w, 0)))
        #: FILLER IS THE TOP OF THE FREQUENCY LIST, not a threshold on idf.
        #:
        #: In a code corpus most words are written once, so the median idf sits
        #: near the maximum and a bar there rejects `board` and `token` along
        #: with `and`. Rank by document frequency instead and call the top one
        #: percent ubiquitous: that is the same shape of rule in any language,
        #: and it is read off this corpus rather than typed in.
        order = sorted(df, key=lambda w: -df[w])
        _DF["filler"] = set(order[:max(1, len(order) // 100)])
    return _DF["fn"]


def _by_topic(ids, report, space, web=None):
    if space is None:
        return sorted(ids, key=lambda x: (len(x) < 4, x))
    import c2e_web
    qs = [w.lower() for w in re.findall(r"[A-Za-z_]+", report)]
    qs = [w for w in qs if space.vec(w) is not None]
    idf = _idf(web) if web is not None else (lambda w: 1.0)
    fill = _DF.get("filler", set())
    keep = [w for w in qs if w not in fill]
    #: A DIRECTION MADE OF FILLER IS NOT A DIRECTION. `and`, `in`, `with` are
    #: in the space and each carries a positive idf, so a raw weight sum passes
    #: any threshold on filler alone. What must be counted is how many words
    #: narrow the corpus MORE THAN ITS TYPICAL WORD does; below two of those,
    #: do not order at all -- an alphabetical list is neutral, a confidently
    #: wrong ordering is not.
    if len(keep) < 2:
        return sorted(ids)
    qs, ws = keep, [idf(w) for w in keep]
    q = space.bag(qs, weights=ws)
    if not q.any():
        return sorted(ids)
    scored = []
    for x in ids:
        pieces = [p.lower() for p in c2e_web.split_ident(x)]
        v = space.bag([p for p in pieces if space.vec(p) is not None])
        scored.append((-(space.cos(q, v) if v.any() else 0.0), x))
    return [x for _, x in sorted(scored)]


def prompt(data):
    head = [
        "A user wrote a bug report in their own words. The project spells",
        "things its own way. Your job is the translation between the two, and",
        "nothing else -- you are not locating the bug.",
        "",
        "For each case you get:",
        "  REPORT   what the user said",
        "  DEAD     words a local search could not match to any name at all",
        "           (a hint about where the gap is, not the whole gap -- a word",
        "            can match the WRONG name just as easily as none)",
        "  NAMES    the identifiers in the region being searched",
        "",
        "Name the identifiers from NAMES that this report is ABOUT. `bot` may",
        "be spelled `ai`. `hangs forever` may be `eof` or `peek`. `circular",
        "imports` may be `lowlinks` and `strongconnect`. Recognition is the",
        "whole task: you are seeing an idea written under a name the user does",
        "not know, and you know both.",
        "",
        "Include the machinery the report implies, not only the words it uses:",
        "a report about a loop that never ends is about whatever ADVANCES the",
        "loop and whatever ENDS it.",
        "",
        "RULES",
        "  - return only strings that appear VERBATIM in that case's NAMES",
        "  - something you cannot place gets nothing; guessing costs the",
        "    caller more than silence does",
        "  - do not return generic plumbing (`run`, `get`, `data`, `value`)",
        "    unless the report is genuinely about it",
        "",
        'Reply with ONLY JSON: {"0": ["ident", ...], "1": [...]}',
        "  -- one flat list per case id, best first, at most 12 per case.",
        "",
    ]
    blocks = []
    for i in sorted(data):
        e = data[i]
        dead = ", ".join(e["dead"]) or NO_DEAD
        blocks.append(f"{'='*64}\nCASE {i}\nREPORT: {e['report']}\n"
                      f"DEAD:   {dead}\n"
                      f"NAMES:  {', '.join(e['idents'])}\n")
    return "\n".join(head) + "\n".join(blocks)


def admit(data, reply, path="llm_expansions.json", web=None):
    """Keep only names that are real identifiers in that case's own scope.

    AND THAT NARROW IT. The prompt asks for no generic plumbing and the model
    mostly complies, but `args`, `add_argument`, `len`, `list` still come back,
    and they are not free: case 7's answer was otherwise the same as a
    hand-written one that reached rank 2, and reached 14 instead. A name that
    lives everywhere in the corpus admits everywhere in the corpus. The test is
    the corpus's own frequency list -- the same top-one-percent rule the query
    side uses -- so it costs nothing to state and nothing to translate.
    """
    fill = set()
    if web is not None:
        _idf(web)
        fill = _DF.get("filler", set())
    out, kept, drop, gen = {}, 0, 0, 0
    for k, v in (reply or {}).items():
        try:
            i = int(k)
        except (TypeError, ValueError):
            continue
        scope = set(data.get(i, {}).get("idents", ()))
        ok = [x for x in (v or []) if x in scope]
        drop += len(v or []) - len(ok)
        n0 = len(ok)
        ok = [x for x in ok if x.lower() not in fill]
        gen += n0 - len(ok)
        kept += len(ok)
        if ok:
            out[str(i)] = ok[:12]
    json.dump(out, open(path, "w"), indent=1)
    return kept, drop, gen


def main():
    os.makedirs(OUT, exist_ok=True)
    pp = os.path.join(OUT, "stage0_prompt.txt")
    rp = os.path.join(OUT, "stage0_reply.json")
    print("  measuring the hole (local pass, model bridge off)...", flush=True)
    data = collect()
    web = _WEB[0] if _WEB else None
    tot = sum(len(e["dead"]) for e in data.values())
    print(f"  {len(data)} cases, {tot} dead words")
    for i in sorted(data):
        print(f"    case {i:>2}  {len(data[i]['idents']):>4} names   "
              f"dead: {', '.join(data[i]['dead']) or '-'}")
    if not data:
        print("  nothing to bridge.")
        return
    txt = prompt(data)
    open(pp, "w", encoding="utf-8").write(txt)
    kb = len(txt) / 1000
    if not os.path.isfile(rp):
        print(f"\n  PAUSED at STAGE 0 (vocabulary bridge)")
        print(f"    prompt {pp}   {kb:.0f} KB, ~{kb*1000/3.4:,.0f} tokens")
        print(f"    write the reply to {rp} and run this again.")
        return
    t = open(rp, encoding="utf-8", errors="replace").read()
    m = re.search(r"```(?:json)?\s*(.*?)```", t, re.S)
    if m:
        t = m.group(1)
    i, j = t.find("{"), t.rfind("}")
    reply = json.loads(t[i:j + 1]) if i >= 0 else {}
    kept, dropped, gen = admit(data, reply, web=web)
    print(f"  admitted {kept} identifiers; rejected {dropped} not in their "
          f"case's scope and {gen} that are ubiquitous in this corpus "
          f"-> llm_expansions.json")
    print(f"  run the rig with llm_w set to use them (llm_fill_only=1).")


if __name__ == "__main__":
    main()
