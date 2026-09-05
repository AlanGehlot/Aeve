"""LoCoMo, measured as a RETRIEVAL problem.

LoCoMo's headline numbers are end-to-end answer accuracy, which needs a
generator and an LLM judge and is therefore a measurement of three things at
once. Its `evidence` field names the exact dialogue turns that support each
answer, so the retrieval half can be measured on its own, with no model in the
loop and nothing to judge: is the evidence in the pool, at what pool size.

That is the number this architecture makes a claim about, and it is the number
the MemTier result (BM25 = dense = hybrid at Recall@2 = 0.390) is about too.

One record = one dialogue turn, which is how a memory store would hold it.
Category 5 is adversarial and is reported separately, never mixed in.
"""
import json
import math
import sys
from collections import Counter, defaultdict

sys.path.insert(0, "/home/claude/memweb")
import memweb


def build(sample):
    """One conversation -> a Web whose doc ids are LoCoMo dia_ids."""
    web = memweb.Web()
    conv = sample["conversation"]
    for k in sorted((k for k in conv if k.startswith("session_") and isinstance(conv[k], list)),
                    key=lambda s: int(s.split("_")[1])):
        for turn in conv[k]:
            txt = turn.get("text") or ""
            blip = turn.get("blip_caption") or ""
            web.add(turn["dia_id"], f"{turn['speaker']}: {txt}\n{blip}".strip())
    return web.finish()


class BM25:
    def __init__(self, web):
        self.web = web
        self.tf, self.dl = [], []
        for _, lines in web.docs:
            t = []
            for ln in lines:
                t += memweb.tokenize(ln)
            self.tf.append(Counter(t))
            self.dl.append(len(t))
        self.avg = sum(self.dl) / max(1, len(self.dl))

    def rank(self, q, k):
        N = self.web.n_docs
        out = []
        for i in range(N):
            s = 0.0
            for t in q:
                f = self.tf[i].get(t, 0)
                if not f:
                    continue
                df = self.web.df.get(t, 0)
                s += (math.log(1 + (N - df + 0.5) / (df + 0.5)) * f * 2.5
                      / (f + 1.5 * (0.25 + 0.75 * self.dl[i] / self.avg)))
            if s:
                out.append((s, self.web.docs[i][0]))
        out.sort(key=lambda x: -x[0])
        return [d for _, d in out[:k]]


def main(path, cats=(1, 2, 3, 4)):
    data = json.load(open(path))
    Ks = (2, 5, 10, 20, 50)
    #: recall = fraction of the question's evidence turns present in the pool.
    #: `any` = at least one. Both are reported: a multi-hop question needs all
    #: of its evidence and reporting only `any` would hide that.
    acc = {m: {"rec": defaultdict(float), "any": defaultdict(int), "n": 0}
           for m in ("bm25", "memweb")}
    percat = defaultdict(lambda: {m: defaultdict(float) for m in ("bm25", "memweb")})
    catn = Counter()
    for sample in data:
        web = build(sample)
        bm = BM25(web)
        sc = memweb.Scorer(web, ctx=1, pool_p=0.5)
        for q in sample["qa"]:
            cat = q.get("category")
            if cat not in cats:
                continue
            ev = [e for e in (q.get("evidence") or []) if isinstance(e, str)]
            if not ev:
                continue
            qt = memweb.tokenize(q["question"])
            L = {t: 1.0 for t in qt if t in web.df}
            pools = {"bm25": bm.rank(qt, max(Ks)),
                     "memweb": [d for d, _, _ in
                                memweb.shortlist(web, sc, qt, (L,), keep=max(Ks))]}
            catn[cat] += 1
            for m, p in pools.items():
                acc[m]["n"] += 1
                for K in Ks:
                    r = sum(e in p[:K] for e in ev) / len(ev)
                    acc[m]["rec"][K] += r
                    acc[m]["any"][K] += any(e in p[:K] for e in ev)
                    percat[cat][m][K] += r
    n = acc["bm25"]["n"]
    print(f"LoCoMo: {len(data)} conversations, {n} questions (categories {cats})\n")
    print(f"{'method':9} " + " ".join(f"R@{K:<5}" for K in Ks) + "   " +
          " ".join(f"any@{K:<3}" for K in Ks))
    for m in ("bm25", "memweb"):
        print(f"{m:9} " + " ".join(f"{acc[m]['rec'][K]/n:6.3f}" for K in Ks) + "   " +
              " ".join(f"{acc[m]['any'][K]/n:6.3f}" for K in Ks))
    print(f"\nby category (recall@2 / recall@10)")
    NAME = {1: "multi-hop", 2: "temporal", 3: "open-domain", 4: "single-hop", 5: "adversarial"}
    for cat in sorted(percat):
        c = catn[cat]
        print(f"  {NAME.get(cat, cat):12} n={c:5}  " +
              "  ".join(f"{m}={percat[cat][m][2]/c:.3f}/{percat[cat][m][10]/c:.3f}"
                        for m in ("bm25", "memweb")))


if __name__ == "__main__":
    main("/home/claude/locomo/locomo10.json")
