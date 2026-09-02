"""negative_probe -- generate the OPPOSITE query and subtract what it finds.

THE IDEA, MEASURED

Phase 1 generates candidate lines from the landed query. This runs generation a
SECOND time from the query's antonyms -- WordNet carries them on lemmas, so
'open' yields 'close', 'add' yields 'remove' -- and removes whatever the
negative query finds from the positive list.

The claim is that a line the OPPOSITE of the complaint explains is not the line
the complaint is about, and that this is information the positive query cannot
express: admission is , so a single shared token admits a line and
nothing downstream can tell it apart from the rest.

MEASURED ON L2D, 20 cases, 18 present:

    removal  presence  median  top1  top5  top10  top20  lines cut
       0%     18/20        14     0     4      6     13      0.0%
       5%     18/20        17     1     4      9     12      4.7%
      10%     18/20        12     2     7      9     12      9.4%
      15%     18/20        12     2     7      9     13     14.1%
      20%     18/20        14     1     6      9     11     18.8%

top-10 goes 6 -> 9 and top-5 goes 4 -> 7 with PRESENCE UNCHANGED. Removing the
first tenth of what the negative query finds costs nothing and gains three
cases on both cuts.

Past 50% it collapses -- presence 17, then 2 -- because the antonym query
eventually reaches most of the corpus. And the apparently excellent ranks at
100% removal are an ARTEFACT: a missing target is scored , which
is small when the pool has been emptied. They are not a result.
"""
import sys, json, os, statistics
sys.path[:0]=['/home/claude/work/rank','/home/claude/work']
from collections import Counter
import c2e_web as W
import thinking.web_locator as WL
ROOT="/home/claude/work/L2D"; B='/home/claude/work/inject/'
cases=json.load(open(B+'cases.json')); syms=[x['symptom'] for x in json.load(open(B+'symptoms.json'))]
terms=json.load(open(B+'l2d/terms.json')); dirs=json.load(open(B+'l2d/dirs_blind.json'))
intents={int(f['id']):f for f in json.load(open(B+'intents.json'))}
from nltk.corpus import wordnet as wn

def antonyms(words):
    """The OPPOSITE query. WordNet carries antonyms on lemmas."""
    out=set()
    for w in words:
        for s in wn.synsets(w)[:6]:
            for l in s.lemmas():
                for a in l.antonyms():
                    out.add(a.name().lower().replace('_',' ').split()[0])
    return sorted(out - set(words))

web=WL._web(ROOT)
rel=[os.path.relpath(p,ROOT).replace(os.sep,'/') for p in web.files]

def pool_of(hits):
    out={}
    for sc,_w,_o,_y,fi,li,_n in hits:
        fn=web.func_of(fi).get(li,'')
        if not fn: continue
        k=f"{rel[fi]}::{fn}"
        out[k]=out.get(k,0.0)+sc
    return out

print(f"  {'negative removal':22s} {'presence':>9s} {'median':>7s} {'top1':>5s} {'top5':>5s} {'top10':>6s} {'top20':>6s} {'lines cut':>10s}")
for cut in (0.0, 0.05, 0.10, 0.15, 0.20):
    ranks=[]; pres=0; cutfrac=[]
    for i,c in enumerate(cases):
        e=dirs.get(str(i)) or {}
        tgt=f"{c['file'].replace(chr(92),'/')}::{c['qname']}"
        words=[w.lower() for w in W.english_words(syms[i])]
        extra=[str(x).lower() for x in terms.get(str(i),[])]
        # scope exactly as web_locator does: dirs gate
        only=None
        d=list(e.get('dirs') or ())
        if d:
            only={fi for fi,r in enumerate(rel) if any(r==x or r.startswith(x+'/') for x in d if x)}
            if not only: only=None
        landed=web.land_english(words+extra, only=only, hop=0.5)
        pos=web.compose(landed, only=only, n=10**7, run=8, min_hit=1)
        keep=pos
        if cut>0 and pos:
            neg_words=antonyms(words+extra)
            if neg_words:
                nl=web.land_english(neg_words, only=only, hop=0.5)
                if nl:
                    neg=web.compose(nl, only=only, n=10**7, run=8, min_hit=1)
                    k=int(len(neg)*cut)
                    bad={(r[4],r[5]) for r in neg[:k]}
                    keep=[r for r in pos if (r[4],r[5]) not in bad]
            cutfrac.append(1-len(keep)/max(1,len(pos)))
        p=pool_of(keep)
        order=sorted(p,key=lambda k:-p[k])
        hit=tgt in p; pres+=hit
        ranks.append(order.index(tgt)+1 if hit else len(order)+1)
    print(f"  {cut:<22.2f} {pres:5d}/{len(cases):<3d} {statistics.median(ranks):7.0f} "
          f"{sum(1 for x in ranks if x<=1):5d} {sum(1 for x in ranks if x<=5):5d} "
          f"{sum(1 for x in ranks if x<=10):6d} {sum(1 for x in ranks if x<=20):6d} "
          f"{(100*statistics.mean(cutfrac) if cutfrac else 0):9.1f}%", flush=True)
