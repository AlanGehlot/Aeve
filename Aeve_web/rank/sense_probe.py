"""sense_probe -- what the sense space alone can do, before any tuning.

    python sense_probe.py --cases l2d/cases.json --symptoms l2d/symptoms.json
                          --intents l2d/intents.json --terms l2d/terms.json
                          --root D:/L2D

Ranks EVERY function in the corpus by sense similarity alone -- no structural
alignment, no lexical score, no name match -- and reports where the real target
landed. That is the honest question about a new layer: does it carry
information by itself, or does it only look useful once three other signals are
carrying it?

Read the median against the corpus size. On L2D, 799 functions:

    random would be           ~400
    sense alone, measured       32

so it is doing something. And the per-case list is where the shape of it
shows: the cases where the report names domain nouns the code also uses
(`dice`, `board`, `settings`, `provider`) land in the top ten, while pure
SYMPTOM reports -- "hangs forever", "crashes with an index error" -- land in
the hundreds, because the meaning of the BUG is not the meaning of the
FUNCTION. `advance` is `self.pos += 1`; nothing about it means "hang".

That failure mode is not a defect to hide, it is the reason the layer is
additive rather than a replacement: the symptom-only cases are exactly the ones
the structural layer exists for.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import warnings

warnings.filterwarnings("ignore", category=SyntaxWarning)

HERE = os.path.dirname(os.path.abspath(__file__))
_up = HERE
for _ in range(4):
    if _up not in sys.path:
        sys.path.insert(0, _up)
    _up = os.path.dirname(_up)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--cases", required=True)
    ap.add_argument("--symptoms", required=True)
    ap.add_argument("--intents", default="")
    ap.add_argument("--terms", default="")
    ap.add_argument("--root", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--explain", type=int, default=3,
                    help="print the matching axes for this many cases")
    a = ap.parse_args()

    import sense as SN
    import c2e_web as W
    try:
        import thinking.web_locator as WL
    except Exception:                                          # noqa: BLE001
        import web_locator as WL                               # type: ignore

    cases = json.load(open(a.cases, encoding="utf-8"))
    cases = cases.get("cases", cases) if isinstance(cases, dict) else cases
    syms = json.load(open(a.symptoms, encoding="utf-8"))
    text = [s.get("symptom", "") if isinstance(s, dict) else str(s) for s in syms]
    terms = json.load(open(a.terms, encoding="utf-8")) if a.terms else {}
    intents = {}
    if a.intents:
        for f in json.load(open(a.intents, encoding="utf-8")):
            intents[int(f.get("id", -1))] = f

    web = WL._web(a.root)
    sp = SN.SenseSpace(web, a.root).build()
    n = len(sp.bags)

    rows, ranks, offs = [], [], []
    for i, c in enumerate(cases):
        tgt = f"{(c.get('file') or '').replace(chr(92), '/')}::{c.get('qname')}"
        words = W.english_words(text[i] if i < len(text) else "")
        try:
            landed = web.land_english(words, only=None, hop=0.5)
        except Exception:                                      # noqa: BLE001
            landed = None
        ops = [o.get("kind") for p in (intents.get(i, {}).get("paths") or ())
               for o in (p.get("ops") or ())]
        q = sp.query(words, landed=landed, flow_ops=ops,
                     extra=terms.get(str(i), []))
        order = sorted(((sp.similarity(q, k), k) for k in sp.bags), reverse=True)
        keys = [k for _s, k in order]
        r = keys.index(tgt) + 1 if tgt in sp.bags else None
        ranks.append(r)
        li, _ls = sp.best_line(q, tgt) if tgt in sp.bags else (None, 0.0)
        real = c.get("line")
        off = abs(li - real) if (li is not None and real is not None) else None
        offs.append(off)
        rows.append({"id": i, "target": tgt, "rank": r, "line_said": li,
                     "line_real": real, "line_off": off,
                     "top": [k for k in keys[:5]],
                     "why": sp.explain(q, tgt) if tgt in sp.bags else []})
        flag = ("  NOT IN THE CORPUS" if r is None
                else "" if r <= 10 else "  (top 20)" if r <= 20
                else "   <-- buried" if r > n // 4 else "")
        ln = ("" if li is None else
              f"  line {li}" + ("" if off is None else f" (real {real}, off {off})"))
        print(f"  {i:3d}  rank {str(r):>5s}/{n}  {tgt}{flag}{ln}")

    ok = [r for r in ranks if r]
    print(f"\n{'=' * 72}")
    print(f"  SENSE ALONE, no other layer  ({len(ok)}/{len(cases)} targets in "
          f"the corpus)")
    print(f"{'=' * 72}")
    if ok:
        print(f"    median rank        {statistics.median(ok):.0f} of {n}"
              f"      (random would be ~{n // 2})")
        print(f"    target in top 10   {sum(1 for r in ok if r <= 10)}/{len(ok)}"
              f"      <- the number worth shipping")
        print(f"    target in top 20   {sum(1 for r in ok if r <= 20)}/{len(ok)}"
              f"      <- worst case the product can live with")
        print(f"    target in top 50   {sum(1 for r in ok if r <= 50)}/{len(ok)}")
        print(f"    buried past a quarter of the corpus  "
              f"{sum(1 for r in ok if r > n // 4)}/{len(ok)}")
    good = [o for o in offs if o is not None]
    if good:
        print(f"\n    AND WHICH LINE -- the per-line meaning, scored against "
              f"the real bug line")
        print(f"    exact              {sum(1 for o in good if o == 0)}/{len(good)}")
        print(f"    within 3 lines     {sum(1 for o in good if o <= 3)}/{len(good)}"
              f"      <- what an LLM would actually be pointed at")
        print(f"    within 10 lines    {sum(1 for o in good if o <= 10)}/{len(good)}")
        print(f"    median offset      {statistics.median(good):.0f} line(s)")
    for row in rows[:a.explain]:
        if row["why"]:
            print(f"\n    case {row['id']} matched on: "
                  f"{[ax for ax, _w in row['why']]}")
    print("""
  A median far below n/2 means the layer carries information on its own. The
  buried cases are the diagnosis: look at whether their reports name anything
  the code also names. If they do not -- "it hangs", "it crashes" -- no meaning
  layer can help, and that is the structural layer's job, not this one's.""")
    if a.out:
        json.dump(rows, open(a.out, "w", encoding="utf-8"), indent=1)
        print(f"\n  wrote {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
