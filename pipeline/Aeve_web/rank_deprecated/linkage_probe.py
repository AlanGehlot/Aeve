import sys, json, os, math, statistics
sys.path[:0]=['/home/claude/work/rank','/home/claude/work']
from collections import Counter, defaultdict
import numpy as np
import c2e_web as W, features as F, sense_vec as SV
import thinking.web_locator as WL
ROOT="/home/claude/work/L2D"; B='/home/claude/work/inject/'
cases=json.load(open(B+'cases.json')); syms=[x['symptom'] for x in json.load(open(B+'symptoms.json'))]
terms=json.load(open(B+'l2d/terms.json')); dirs=json.load(open(B+'l2d/dirs_blind.json'))
intents={int(f['id']):f for f in json.load(open(B+'intents.json'))}
def _d(c,f):
    e=dirs.get(str(c.get('id'))) or {}; return list(e.get(f) or ())
ret=F.default_retriever(lambda c:ROOT,max_funcs=900,hop=0.5,
    terms_of=lambda c: terms.get(str(c.get('id')),[]),
    dirs_of=lambda c:_d(c,'dirs'), prefer_of=lambda c:_d(c,'prefer'))
web=WL._web(ROOT)
rel=[os.path.relpath(p,ROOT).replace(os.sep,'/') for p in web.files]

# ---- the REAL linkage graph, from ast: defs, uses, attrs, calls, classes ---
EDGES=json.load(open('/tmp/edges.json'))
# ---- bags -----------------------------------------------------------------
fbag=defaultdict(Counter); calls=defaultdict(Counter)
for fi,li,seq in web.lines:
    fn=web.func_of(fi).get(li,'')
    if not fn: continue
    k=f"{rel[fi]}::{fn.split('.')[-1]}"
    prev=''
    for t in seq:
        if t[:1].isalpha():
            for p in W.split_ident(t):
                if len(p)>=3: fbag[k][p.lower()]+=1
edges={k:v for k,v in EDGES.items()}
ov=len(set(edges)&set(fbag))
print(f"  linkage graph: {sum(len(v) for v in edges.values()):,} weighted edges; "
      f"{ov}/{len(fbag)} functions matched by key")

qw=[]
for i in range(len(cases)):
    qw+=[w.lower() for w in W.english_words(syms[i])]+[str(x).lower() for x in terms.get(str(i),[])]
vocab,index,V=SV.embed(web,qw,32,0.5,0,verbose=False)

CONF=[("base (no linkage)",0.0,0),("linkage only",1.0,2)]
BETA=[0.1,0.25,0.5]
for b in BETA: CONF.append((f"base + {b} x linkage",b,2))
CONF.append(("rank fusion (RRF)",-1,2))
R={c[0]:[] for c in CONF}; detail={}
for i,c in enumerate(cases):
    c.setdefault('id',i)
    tgt=f"{c['file'].replace(chr(92),'/')}::{c['qname']}"
    got=ret(c,syms[i],intents.get(i,{}).get('possible_names',[]))
    pool=[]
    for k,p,n,s in got:
        r=p.replace('\\','/'); rr=ROOT.replace('\\','/')
        if r.lower().startswith(rr.lower()+'/'): r=r[len(rr)+1:]
        kk=f"{r}::{str(n).split('.')[-1]}"
        if kk in fbag: pool.append(kk)
    pool=sorted(set(pool)); miss=len(pool)+1
    hit=tgt in pool
    pdf=Counter()
    for k in pool: pdf.update(fbag[k].keys())
    idf={p:math.log(max(2,len(pool))/n) for p,n in pdf.items() if n}
    words=[w.lower() for w in W.english_words(syms[i])]+[str(x).lower() for x in terms.get(str(i),[])]
    qb=Counter()
    for t in words:
        for p in W.split_ident(t):
            if len(p)>=3: qb[p.lower()]+=1
    q=SV.point_of(qb,index,V,idf)
    base={}
    for k in pool:
        fp=SV.point_of(fbag[k],index,V,idf)
        base[k]=float(q@fp) if (q is not None and fp is not None) else 0.0
    lo=min(base.values()) if base else 0
    base={k:v-lo for k,v in base.items()}
    idxp={k:j for j,k in enumerate(pool)}
    # the propagated component, computed once
    prop=defaultdict(float); cur=dict(base)
    for h in range(2):
        nxt=defaultdict(float)
        for caller,v in cur.items():
            outs={x:w for x,w in (edges.get(caller) or {}).items() if x in idxp}
            tot=sum(outs.values())
            if not outs or v<=0 or tot<=0: continue
            for x,w in outs.items(): nxt[x]+=v*w/tot
        for k,v in nxt.items(): prop[k]+=(0.5**h)*v
        cur=nxt
    def norm(d):
        vals=[d.get(k,0.0) for k in pool]; lo,hi=min(vals),max(vals)
        return {k:((d.get(k,0.0)-lo)/(hi-lo) if hi>lo else 0.0) for k in pool}
    nb,np_=norm(base),norm(prop)
    rb={k:j+1 for j,k in enumerate(sorted(pool,key=lambda k:-base.get(k,0)))}
    rp={k:j+1 for j,k in enumerate(sorted(pool,key=lambda k:-prop.get(k,0)))}
    for label,alpha,hops in CONF:
        if alpha==0.0: sc=base
        elif alpha==1.0: sc=prop
        elif alpha<0: sc={k:1.0/(60+rb[k])+1.0/(60+rp[k]) for k in pool}
        else: sc={k:nb[k]+alpha*np_[k] for k in pool}
        order=sorted(pool,key=lambda k:-sc.get(k,0.0))
        R[label].append(order.index(tgt)+1 if hit else miss)
    detail[i]=(tgt,R["base (no linkage)"][-1],R["rank fusion (RRF)"][-1],R["base + 0.25 x linkage"][-1])
print(f"\n  {'configuration':22s} {'median':>7s} {'top1':>5s} {'top5':>5s} {'top10':>6s} {'top20':>6s}")
for label,_a,_h in CONF:
    rr=R[label]
    print(f"  {label:22s} {statistics.median(rr):7.0f} {sum(1 for x in rr if x<=1):5d} "
          f"{sum(1 for x in rr if x<=5):5d} {sum(1 for x in rr if x<=10):6d} {sum(1 for x in rr if x<=20):6d}")
print("\n  the cases the diagnosis said this should fix:")
for i in (9,10,15,16,11,0,8):
    t,b,l,m=detail[i]; print(f"    {i:3d} {t[:42]:42s} base {b:4d}  RRF {l:4d}  +0.25 {m:4d}")
