"""sense_synth -- write the code the bug WOULD live in, then go find it.

    python sense_synth.py --cases l2d/cases.json --symptoms l2d/symptoms.json
                          --intents l2d/intents.json --terms l2d/terms.json
                          --root D:/L2D

THE ARGUMENT, AND THE MEASUREMENT BEHIND IT

Every other approach here compares the report to the code AS THEY ARE:

    "the parser skips a token"  -> axes \\
                                          cosine
    self.pos += 1               -> axes /

and those two have almost no vocabulary in common, which is why sense-alone
gets 3/20 at rank 1 on the L2D bugs.

But the roundtrip probe scored 16/20 at rank 1 with the same space, the same
scorer and the same functions. The only thing that changed was that its query
was CODE-SHAPED -- generated out of code rather than written by a person.

That is not a curiosity about a weak test. It is a measurement saying: make the
query look like code and the matching works. So:

    report + swapped identifiers + terms + guessed flow
        -> SYNTHESISE the source text this bug would live in
        -> tokenise it with `c2e_web.line_tokens`, the SAME tokeniser the
           corpus went through
        -> compare code against code

The report is never compared to code. It is turned into code first.

WHAT IS ACTUALLY GENERATED

The flow already carries structure -- `BRANCH_TRUE` with operator `NotEq` on
`(v1, CONST)`, `AUGASSIGN` on target `streak` with operator `Add`. The
placeholders `f0`/`v0`/`v1` are filled from identifiers THIS REPO ACTUALLY HAS,
ranked by the landed weight (the project-dictionary swap), the model's terms,
and its guessed names. So for L2D case 4 it writes something close to

    consecutive_sixes(roll)
    if extra_rolls != 1:
        streak = streak + 1
    return streak

Several fillings are tried, because which identifier goes in which slot is a
guess; the best-scoring one is kept. That is a search over a handful of
hypotheses, not a single shot.

KEYWORDS COME FROM THE GRAMMAR. `if`, `while`, `return` are read back out of
the `.scm` capture map that `sense.py` already built, so the generated text is
in the target language rather than in Python. The OPERATOR symbols are the one
table here, and they are near-universal across C-family syntax.
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import statistics
import sys
import warnings
from collections import Counter

warnings.filterwarnings("ignore", category=SyntaxWarning)

HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.dirname(os.path.dirname(HERE)), os.path.dirname(HERE), HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

#: AST operator names -> source symbols. `flow_schema` names them the way
#: Python's ast does so the guess and the real code produce identical
#: signatures; this turns them back into text. The only syntax table in the
#: file, and every symbol here is the same in C, Java, Go, Rust and JS.
SYMBOL = {
    "Eq": "==", "NotEq": "!=", "Lt": "<", "LtE": "<=", "Gt": ">", "GtE": ">=",
    "In": "in", "NotIn": "not in", "Is": "is", "IsNot": "is not",
    "Add": "+", "Sub": "-", "Mult": "*", "Div": "/", "FloorDiv": "//",
    "Mod": "%", "Pow": "**", "BitAnd": "&", "BitOr": "|",
    "And": "and", "Or": "or", "Not": "not",
}
PLACEHOLDER = ("f0", "f1", "f2", "v0", "v1", "v2", "v3", "a0", "a1")


def keywords_from_grammar(sp):
    """capture -> the tokens that carry it, straight from `sense.cap_of`.

    `sense` already read `highlights.scm` into {token: capture}; reversing it
    gives the real keywords of whatever language this is. Python yields `if`,
    `while`, `return`; a Rust grammar would yield `loop` and `match` with
    nothing here changing.
    """
    back = {}
    for tok, cap in sp.cap_of.items():
        short = ".".join(cap.split(".")[:3])
        back.setdefault(short, []).append(tok)
    def pick(*wants, default=""):
        #: PREFER THE TOKEN THAT IS THE CAPTURE'S OWN LAST SEGMENT. Taking the
        #: shortest token instead produced `from` for `keyword.return`, because
        #: some grammars group `return`/`from`/`yield` under one capture and
        #: `from` is shorter. Every generated RETURN then emitted an import
        #: keyword -- a silent corruption of every synthesised line.
        for w in wants:
            for cap, toks in back.items():
                if not cap.endswith(w) or not toks:
                    continue
                tail = cap.split(".")[-1]
                if tail in toks:
                    return tail
                for t in sorted(toks, key=len):
                    if t.startswith(tail[:3]):
                        return t
                return sorted(toks, key=len)[0]
        return default
    return {
        "if": pick("conditional", "conditional.if", default="if"),
        "loop": pick("repeat", default="while"),
        "return": pick("return", default="return"),
        "try": pick("exception", default="try"),
    }


def identifier_pool(web, landed, terms, names, words, n=12):
    """Real identifiers of THIS repo, best first, to fill the placeholders.

    Order matters more than length. The landed weights come out of the project
    dictionary and already encode how confidently the report's English reached
    each identifier (1.0 rule one, 0.9 the repo speaks it, 0.7 x sim through
    WordNet), so they lead. A guess that is not a real identifier here is
    dropped rather than invented -- generating `parse_timestamp` into a repo
    that has no such name produces text no line can match.
    """
    have = set(web.vocab)
    ranked, seen = [], set()

    def push(tok, w):
        t = str(tok).lower()
        if t in seen or t not in have or len(t) < 3:
            return
        seen.add(t)
        ranked.append((w, t))

    for tok, w in sorted((landed or {}).items(), key=lambda kv: -kv[1]):
        if w >= 0.5:
            push(tok, float(w))
    for t in terms or ():
        push(t, 0.75)
    for t in names or ():
        push(t, 0.7)
        for piece in str(t).split("_"):
            push(piece, 0.55)
    for t in words or ():
        push(t, 0.5)
    ranked.sort(key=lambda kv: -kv[0])
    return [t for _w, t in ranked[:n]]


def render(path, mapping, kw):
    """One flow path -> source text, with placeholders substituted."""
    def nm(x):
        x = str(x)
        if x == "CONST":
            return "1"
        if x in ("NONE", "TRUE", "FALSE"):
            return x.lower()
        return mapping.get(x, x)

    out, indent = [], ""
    for op in path.get("ops") or ():
        k = op.get("kind", "")
        args = [nm(a) for a in (op.get("args") or ())]
        tgt = nm(op.get("target") or "")
        sym = SYMBOL.get(op.get("operator") or "", "")
        if k == "CALL":
            out.append(f"{indent}{nm(op.get('callee') or 'f0')}"
                       f"({', '.join(args)})")
        elif k in ("BRANCH_TRUE", "BRANCH_FALSE", "MATCH_CASE"):
            cond = (f"{args[0]} {sym} {args[1]}" if len(args) >= 2 and sym
                    else (args[0] if args else "v0"))
            if k == "BRANCH_FALSE" and sym:
                cond = f"not ({cond})"
            out.append(f"{indent}{kw['if']} {cond}:")
            indent += "    "
        elif k == "LOOP_BODY":
            out.append(f"{indent}{kw['loop']} {args[0] if args else 'v0'}:")
            indent += "    "
        elif k == "ASSIGN":
            out.append(f"{indent}{tgt or 'v0'} = {' '.join(args) or '1'}")
        elif k == "AUGASSIGN":
            a = args[1] if len(args) >= 2 else "1"
            out.append(f"{indent}{tgt or 'v0'} = {tgt or 'v0'} {sym or '+'} {a}")
        elif k == "RETURN":
            out.append(f"{indent}{kw['return']} {' '.join(args)}")
        elif k == "YIELD":
            out.append(f"{indent}yield {' '.join(args)}")
        elif k == "RAISE":
            out.append(f"{indent}raise {args[0] if args else 'error'}")
        elif k in ("TRY", "EXCEPT", "FINALLY"):
            out.append(f"{indent}{kw['try']}:")
            indent += "    "
        elif k == "ASSERT":
            out.append(f"{indent}assert {' '.join(args) or 'v0'}")
        elif k in ("BREAK", "CONTINUE"):
            out.append(f"{indent}{k.lower()}")
        elif k == "WITH":
            out.append(f"{indent}with {args[0] if args else 'v0'}:")
            indent += "    "
        elif k == "IMPORT":
            out.append(f"{indent}import {args[0] if args else 'v0'}")
        elif k == "NESTED_DEF":
            out.append(f"{indent}def {tgt or 'f0'}({', '.join(args)}):")
            indent += "    "
    return "\n".join(out)


def bag_of_source(sp, text):
    """Generated source -> a bag, through the SAME path real lines took.

    `c2e_web.line_tokens` is the corpus's own tokeniser, and `_add` is the same
    projection `sense.build` used, so nothing about this bag is special-cased.
    If the generated text were pasted into the repo it would produce exactly
    this.
    """
    import c2e_web as W
    counts = Counter()
    for t in W.line_tokens(text):
        cap = sp.cap_of.get(t)
        if cap:
            counts[f"@{cap}"] += 1
        elif t[:1].isalpha():
            for piece in W.split_ident(t):
                if len(piece) >= 3:
                    counts[piece.lower()] += 1
    acc = Counter()
    sp._add(acc, counts, 1.0)
    out = {}
    sq = 0.0
    for a, v in acc.items():
        w = v * sp.idf.get(a, 0.0)
        if w:
            out[a] = w
            sq += w * w
    norm = (sq ** 0.5) or 1.0
    return {a: v / norm for a, v in out.items()}


def synthesise(sp, intent, pool, kw, tries=8):
    """-> [(text, bag)] -- several fillings of the placeholders.

    WHICH identifier belongs in WHICH slot is exactly what nobody knows, so it
    is searched rather than assumed: the highest-weight identifiers are rotated
    through the slots and every rendering is kept. Scoring picks the winner,
    which is honest -- an unranked guess would be pretending to know.
    """
    paths = intent.get("paths") or []
    if not paths or not pool:
        return []
    slots = []
    for p in paths:
        for op in p.get("ops") or ():
            for x in [op.get("callee"), op.get("target")] + list(op.get("args") or ()):
                if isinstance(x, str) and x in PLACEHOLDER and x not in slots:
                    slots.append(x)
    out = []
    if not slots:
        text = "\n\n".join(render(p, {}, kw) for p in paths)
        text += "\n" + " ".join(pool[:8])
        return [(text, bag_of_source(sp, text))]
    for shift in range(min(tries, max(1, len(pool)))):
        mapping = {s: pool[(i + shift) % len(pool)] for i, s in enumerate(slots)}
        text = "\n\n".join(render(p, mapping, kw) for p in paths)
        #: THE UNPLACED IDENTIFIERS STILL BELONG IN THE TEXT. The flow has a
        #: handful of slots and the swap usually produces more names than that;
        #: dropping the surplus would throw away the strongest evidence the
        #: project dictionary produced.
        rest = [t for t in pool if t not in mapping.values()][:6]
        if rest:
            text += "\n" + " ".join(rest)
        out.append((text, bag_of_source(sp, text)))
    return out


# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--cases", required=True)
    ap.add_argument("--symptoms", required=True)
    ap.add_argument("--intents", required=True)
    ap.add_argument("--terms", default="")
    ap.add_argument("--root", required=True)
    ap.add_argument("--tries", type=int, default=8)
    ap.add_argument("--pool", type=int, default=12)
    ap.add_argument("--show", type=int, default=3, help="print this many texts")
    ap.add_argument("--out", default="")
    a = ap.parse_args()

    import sense as SN
    import c2e_web as W
    try:
        import thinking.web_locator as WL
    except Exception:                                          # noqa: BLE001
        import web_locator as WL                               # type: ignore

    cases = json.load(open(a.cases, encoding="utf-8"))
    cases = cases.get("cases", cases) if isinstance(cases, dict) else cases
    syms = [s.get("symptom", "") if isinstance(s, dict) else str(s)
            for s in json.load(open(a.symptoms, encoding="utf-8"))]
    terms = json.load(open(a.terms, encoding="utf-8")) if a.terms else {}
    intents = {}
    for f in json.load(open(a.intents, encoding="utf-8")):
        intents[int(f.get("id", -1))] = f

    web = WL._web(a.root)
    sp = SN.SenseSpace(web, a.root).build()
    kw = keywords_from_grammar(sp)
    print(f"  grammar keywords in use: {kw}")
    n = len(sp.bags)

    rows, ranks, base_ranks = [], [], []
    for i, c in enumerate(cases):
        tgt = f"{(c.get('file') or '').replace(chr(92), '/')}::{c.get('qname')}"
        words = W.english_words(syms[i] if i < len(syms) else "")
        try:
            landed = web.land_english(words, only=None, hop=0.5)
        except Exception:                                      # noqa: BLE001
            landed = None
        it = intents.get(i, {})
        pool = identifier_pool(web, landed, terms.get(str(i), []),
                               it.get("possible_names", []), words, a.pool)
        cands = synthesise(sp, it, pool, kw, a.tries)

        #: THE BASELINE, ON THE SAME LINE BAGS. Without it a number here means
        #: nothing -- the question is not "does synthesis work" but "does
        #: synthesis beat projecting the report straight in".
        ops = [o.get("kind") for p in (it.get("paths") or ())
               for o in (p.get("ops") or ())]
        qb = sp.query(words, landed=landed, flow_ops=ops,
                      extra=terms.get(str(i), []))

        best_by_fn, base_by_fn = {}, {}
        for key in sp.bags:
            rowsl = sp.lines.get(key) or [(0, sp.bags[key])]
            b = 0.0
            for _li, lb in rowsl:
                for _t, gb in cands:
                    v = SN._dot(gb, lb)
                    if v > b:
                        b = v
            best_by_fn[key] = b
            base_by_fn[key] = sp.similarity(qb, key)

        def rank_in(d):
            order = sorted(d.items(), key=lambda kv: -kv[1])
            return next((j + 1 for j, (k, _v) in enumerate(order) if k == tgt), n)
        r, rb = rank_in(best_by_fn), rank_in(base_by_fn)
        ranks.append(r)
        base_ranks.append(rb)
        mark = "  BETTER" if r < rb else ("  worse" if r > rb else "")
        print(f"  {i:3d}  synth {r:4d}/{n}   report {rb:4d}/{n}{mark}   {tgt}")
        rows.append({"id": i, "target": tgt, "rank_synth": r, "rank_report": rb,
                     "pool": pool, "texts": [t for t, _b in cands[:2]]})
        if i < a.show and cands:
            print(f"        pool: {pool[:8]}")
            for ln in cands[0][0].splitlines()[:8]:
                print(f"        | {ln}")

    print(f"\n{'=' * 72}\n  SYNTHESIS vs PROJECTING THE REPORT   "
          f"({len(cases)} cases, {n} functions)\n{'=' * 72}")
    print(f"  {'':10s} {'median':>7s} {'top1':>6s} {'top5':>6s} {'top10':>6s} "
          f"{'top20':>6s}")
    for label, rr in (("synth", ranks), ("report", base_ranks)):
        print(f"  {label:10s} {statistics.median(rr):7.0f} "
              f"{sum(1 for x in rr if x <= 1):6d} {sum(1 for x in rr if x <= 5):6d} "
              f"{sum(1 for x in rr if x <= 10):6d} "
              f"{sum(1 for x in rr if x <= 20):6d}")
    win = sum(1 for x, y in zip(ranks, base_ranks) if x < y)
    los = sum(1 for x, y in zip(ranks, base_ranks) if x > y)
    print(f"\n  synthesis beat the report on {win}/{len(ranks)} cases, "
          f"lost on {los}, tied on {len(ranks) - win - los}")
    print("""
  READ THE PAIRS, NOT THE TOTALS. 20 cases cannot separate two aggregates, but
  a case where synthesis wins by hundreds of places is telling you something
  specific about that report -- and so is one where it loses.""")
    if a.out:
        json.dump(rows, open(a.out, "w", encoding="utf-8"), indent=1)
        print(f"\n  wrote {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
