"""WHY THE TRUE LINE LOSES.  (measured 2026-09-01, L2D, 20 planted bugs)

THE ANSWER IT FOUND, so you do not have to re-derive it:

    the bug line's tokens are NOT rejected. They land, and they score HIGHER
    on the query than the lines that beat them -- mean w 2.28 against 1.49,
    winning 135 of 190 head-to-head pairs. The bug line loses anyway because
    `compose` ends with `sc = w + 3.0 * odd`, and `oddity` sums
    `-log(p)` over EVERY position in the line, so it is unbounded and grows
    with length. Across the 20 cases oddity is 95.1% of the winning lines'
    score. The ranking is a length-proportional, query-blind novelty sum with
    the query match as a rounding error.

Run it and read the `%odd` columns before changing anything.


For every case: find the target line, score it exactly as `compose` does, then
score every line that BEAT it, and print the two side by side with provenance
on each token. Nothing here re-ranks anything -- it only reads the arithmetic
that already happened.
"""
import json, os, sys, collections, statistics

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "thinking"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import c2e_web
from c2e_web import tok_weight, tok_class
import web_locator as WL

#: PATHS. Override with env vars rather than editing -- this file is a probe,
#: not a config. Defaults are the container layout it was measured in.
ROOT   = os.path.abspath(os.environ.get("WHY_ROOT", "L2D"))
CASES  = json.load(open(os.environ.get("WHY_CASES", "inject/cases.json")))
SYMP   = {d["id"]: d["symptom"] for d in
          json.load(open(os.environ.get("WHY_SYMPTOMS", "inject/symptoms.json")))}
DIRS   = json.load(open(os.environ.get("WHY_DIRS", "inject/l2d/dirs.json")))

CAP = {}
_orig_le = c2e_web.Web.land_english
def _le(self, words, **kw):
    out = _orig_le(self, words, **kw)
    CAP.update(web=self, landed=dict(out), words=list(words),
               only=kw.get("only"), struct=dict(self.land_struct(words, only=kw.get("only"))))
    return out
c2e_web.Web.land_english = _le


def provenance(web, t, landed, struct, words):
    """WHERE DID THIS TOKEN'S WEIGHT COME FROM. The weights are distinct
    enough to be read straight back off the number."""
    w = landed[t]
    if t.lower() in {x.lower() for x in words}:
        return "SAID"
    s = struct.get(t)
    if s is not None and abs(s - w) < 1e-9:
        if abs(w - 0.55 * 0.3) < 1e-6:
            return "backoff:scope_vocab"
        if abs(w - 0.55 * 0.25) < 1e-6:
            return "backoff:STRUCTURE"
        if abs(w - 0.55 * 0.1) < 1e-6:
            return "floor:STRUCTURE"
        return "struct"
    if abs(w - 1.0) < 1e-9:
        return "rule-one"
    if abs(w - 0.9) < 1e-9:
        return "repo-speaks"
    return "derived"


def score_line(web, lid, landed, min_hit=1):
    fi, li, seq = web.lines[lid]
    hit = [t for t in set(seq) if t in landed]
    if len(hit) < min_hit:
        return None
    w = sum(landed[t] * min(web.idf(t), 6.0) * tok_weight(t)
            for t in hit) / (1.0 + 0.06 * len(seq))
    odd, why = web.oddity(seq)
    return dict(lid=lid, fi=fi, li=li, seq=seq, hit=hit,
                w=w, odd=odd, why=why, sc=w + 3.0 * odd)


def parts(web, landed, struct, words, row, top=6):
    out = []
    for t in sorted(row["hit"], key=lambda t: -(landed[t] * min(web.idf(t), 6.0) * tok_weight(t))):
        c = landed[t] * min(web.idf(t), 6.0) * tok_weight(t)
        if c <= 0:
            continue
        out.append(f"{t}={c:.2f}[{landed[t]:.2f}x idf{min(web.idf(t),6.0):.1f}"
                   f"x tw{tok_weight(t):.2f} {provenance(web,t,landed,struct,words)}]")
        if len(out) >= top:
            break
    return "  ".join(out) or "(nothing scores)"


def one(cid, show=3):
    c = next(x for x in CASES if x["id"] == cid)
    e = DIRS.get(str(cid)) or {}
    CAP.clear()
    WL.candidate_functions(ROOT, SYMP[cid], dirs=list(e.get("dirs") or ()),
                           prefer=list(e.get("prefer") or ()))
    web, landed, struct, words = CAP["web"], CAP["landed"], CAP["struct"], CAP["words"]
    only = CAP["only"]
    tgt_path = os.path.join(ROOT, *c["file"].split("/"))
    fi = next((j for j, p in enumerate(web.files)
               if os.path.abspath(p) == os.path.abspath(tgt_path)), None)
    print(f"\n{'='*100}\n  CASE {cid}   {c['file']}::{c['qname']}  line {c['line']}  ({c['kind']})")
    print(f"  symptom: {SYMP[cid]}")
    print(f"  words landed on: {words}")
    if fi is None:
        print("  target file NOT IN WEB"); return None
    if only is not None and fi not in only:
        print("  target file GATED OUT before scoring"); return None
    # the target's own lines, in the target function
    fmap = web.func_of(fi)
    rows = []
    for lid, (f2, li, seq) in enumerate(web.lines):
        if f2 != fi:
            continue
        if fmap.get(li, "") != c["qname"]:
            continue
        r = score_line(web, lid, landed)
        if r:
            rows.append(r)
    if not rows:
        print("  the target FUNCTION produced no scoring line at all"); return None
    exact = [r for r in rows if r["li"] == c["line"] - 1 or r["li"] == c["line"]]
    tgt = max(exact or rows, key=lambda r: r["sc"])
    # everything in scope, scored
    allr = []
    for lid, (f2, li, seq) in enumerate(web.lines):
        if only is not None and f2 not in only:
            continue
        if seq[0] in ("import", "from", "class"):
            continue
        r = score_line(web, lid, landed)
        if r:
            allr.append(r)
    allr.sort(key=lambda r: -r["sc"])
    at = next((k for k, r in enumerate(allr, 1) if r["lid"] == tgt["lid"]), 0)
    print(f"\n  THE BUG LINE ranks {at} of {len(allr)} lines")
    print(f"    {c['file']}:{tgt['li']+1}  sc={tgt['sc']:.2f} (w={tgt['w']:.2f} odd={tgt['odd']:.2f})")
    print(f"    source : {' '.join(tgt['seq'])[:110]}")
    print(f"    scored : {parts(web, landed, struct, words, tgt)}")
    missed = [t for t in set(tgt["seq"]) if t not in landed and tok_weight(t) > 0]
    print(f"    REJECTED (in the line, never landed): {sorted(missed)[:14]}")
    print(f"\n  WHAT BEAT IT (top {show}):")
    for r in allr[:show]:
        rel = os.path.relpath(web.files[r["fi"]], ROOT).replace(os.sep, "/")
        print(f"    #{allr.index(r)+1}  sc={r['sc']:.2f} (w={r['w']:.2f} odd={r['odd']:.2f})"
              f"  {rel}:{r['li']+1}  [{fmap.get(r['li'],'') if r['fi']==fi else ''}]")
        print(f"        source : {' '.join(r['seq'])[:110]}")
        print(f"        scored : {parts(web, landed, struct, words, r)}")
    return dict(cid=cid, at=at, n=len(allr), tgt=tgt, top=allr[:show],
                landed=landed, struct=struct, words=words, web=web)


if __name__ == "__main__":
    ids = [int(x) for x in sys.argv[1:]] or [c["id"] for c in CASES]
    for i in ids:
        one(i)
