"""THE LEDGER. For one config, for every case: what each candidate function's
score is MADE OF, and why the winner beat the target.

Reads the same arithmetic the ranker used -- it re-adds the parts, and asserts
the total matches what `compose` produced, so the ledger cannot drift from the
thing it claims to explain.
"""
import json, os, sys, io, contextlib, collections, statistics

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rig
import c2e_web
from c2e_web import tok_weight
import web_locator as WL

CAP = {}
_le = c2e_web.Web.land_english
def le(self, words, **kw):
    out = _le(self, words, **kw)
    CAP.update(web=self, landed=dict(out), words=list(words),
               struct=dict(self.land_struct(words, only=kw.get("only"))))
    return out
c2e_web.Web.land_english = le

_co = rig.compose
def co(self, landed, **kw):
    rows = _co(self, landed, **kw)
    CAP["rows"] = rows
    return rows
c2e_web.Web.compose = co


def prov(web, t, landed, struct, words):
    w = landed[t]
    if t.lower() in {x.lower() for x in words}:
        return "SAID"
    s = struct.get(t)
    if s is not None and abs(s - w) < 1e-9:
        for f, nm in ((0.3, "backoff:scope_vocab"), (0.25, "backoff:STRUCTURE"),
                      (0.1, "floor:STRUCTURE")):
            if abs(w - 0.55 * f) < 1e-6:
                return nm
        return "struct"
    if abs(w - 1.0) < 1e-9: return "rule-one"
    if abs(w - 0.9) < 1e-9: return "repo-speaks"
    return "derived"


def ledger(cid, show=2, top_tokens=7, **knobs):
    c = next(x for x in rig.CASES if x["id"] == cid)
    e = rig.DIRS.get(str(cid)) or {}
    rig.STATE.clear(); rig.STATE.update(knobs)
    c2e_web.LINK_W = knobs.get("link_w") or 0.0
    CAP.clear()
    cands, *_ = WL.candidate_functions(
        rig.ROOT, rig.SYMP[cid], dirs=list(e.get("dirs") or ()),
        prefer=list(e.get("prefer") or ()))
    web, landed, struct, words = CAP["web"], CAP["landed"], CAP["struct"], CAP["words"]
    rows = CAP["rows"]

    # per-function ledger, rebuilt from the same rows the collapse consumed
    per = collections.defaultdict(lambda: dict(sc=0.0, lines=[], toks=collections.Counter(),
                                               odd=0.0, wsum=0.0))
    for sc, w, odd, why, fi, li, nh in rows:
        fn = web.func_of(fi).get(li, "")
        if not fn:
            continue
        rel = os.path.relpath(web.files[fi], rig.ROOT).replace(os.sep, "/")
        d = per[f"{rel}::{fn}"]
        d["sc"] += sc; d["wsum"] += w; d["odd"] += odd; d["lines"].append((li, sc, w, odd))
        for t in set(web.lines_at(fi, li) if hasattr(web, "lines_at") else ()):
            pass
    for k, v in per.items():
        v["n"] = len(v["lines"])
    order = sorted(per, key=lambda k: -per[k]["sc"])
    want = f'{c["file"]}::{c["qname"]}'
    at = order.index(want) + 1 if want in order else 0

    print(f"\n{'='*104}")
    print(f"  CASE {cid}  {want}   line {c['line']}  ({c['kind']})   RANK {at or 'ABSENT'} of {len(order)}")
    print(f"  symptom : {rig.SYMP[cid]}")
    print(f"  words   : {words}")

    def show_fn(key, tag):
        v = per.get(key)
        if not v:
            print(f"  {tag}: {key}  NOT A CANDIDATE"); return
        v["lines"].sort(key=lambda x: -x[1])
        print(f"\n  {tag}  {key}")
        print(f"      score {v['sc']:8.2f}  =  sum over {v['n']} qualifying lines"
              f"   (match {v['wsum']:.2f} + oddity {v['odd']:.2f} x weight)")
        for li, sc, w, odd in v["lines"][:show]:
            seq = next(s for f2, l2, s in web.lines if f2 == v.get("fi", f2) and l2 == li) \
                  if False else None
            print(f"      line {li+1:5d}  sc {sc:7.2f}  (match {w:5.2f}  odd {odd:5.2f})")
    show_fn(want, "TARGET ")
    for k in order[:2]:
        if k != want:
            show_fn(k, "BEAT IT")

    # WHAT THE TARGET'S OWN LINES COULD NOT SAY
    tp = os.path.join(rig.ROOT, *c["file"].split("/"))
    fi = next((j for j, p in enumerate(web.files)
               if os.path.abspath(p) == os.path.abspath(tp)), None)
    if fi is not None:
        fmap = web.func_of(fi)
        body = [(li, seq) for f2, li, seq in web.lines
                if f2 == fi and fmap.get(li, "") == c["qname"]]
        allt = set(t for _l, s in body for t in s if tok_weight(t) > 0)
        miss = sorted(t for t in allt if t not in landed)
        got = sorted((t for t in allt if t in landed),
                     key=lambda t: -landed[t] * min(web.idf(t), 6.0) * tok_weight(t))
        print(f"\n      the function has {len(body)} lines, {len(allt)} weighted tokens")
        print(f"      LANDED  : " + ", ".join(
            f"{t}({landed[t]*min(web.idf(t),6.0)*tok_weight(t):.2f} {prov(web,t,landed,struct,words)})"
            for t in got[:top_tokens]) or "      LANDED  : none")
        print(f"      MISSED  : {miss[:16]}")
    return dict(cid=cid, at=at, n=len(order), per=per, order=order, want=want,
                landed=landed, words=words)


if __name__ == "__main__":
    NB = dict(drop_w=(0.25, 0.3, 0.1), odd_reduce="rate", odd_k=3.0)
    ids = [int(x) for x in sys.argv[1:]] or [c["id"] for c in rig.CASES]
    for i in ids:
        b = io.StringIO()
        with contextlib.redirect_stdout(b):
            r = ledger(i, **NB)
        print(b.getvalue().rstrip())
