import json, contextlib, io, rig
NB=dict(drop_w=(0.25,0.3,0.1), odd_reduce="rate", odd_k=3.0)
S=dict(seam_under=True, seam_stem=True, name_w=2.0, **NB)
def q(l,**k):
    b=io.StringIO()
    with contextlib.redirect_stdout(b): return rig.run(l,**k)
a=q("base"); f=q("full",**S); m=q("full+max", collapse="max", **S); z=q("leak")
print(f"  {'':46s} {'pres':>6} {'med':>5} {'t1':>4} {'t5':>4} {'t10':>5} {'t20':>5}")
for lab,d in (("today",a),("full stack",f),("full stack + collapse max",m),("today (leak check)",z)):
    print(f"  {lab:46s} {d['presence']:>3}/20 {d['med']:>5} {d['top1']:>4} "
          f"{d['top5']:>4} {d['top10']:>5} {d['top20']:>5}")
C=json.load(open("inject/cases.json"))
print(f"\n  {'case':42s} {'today':>6} {'full':>6} {'+max':>6}")
for x,p,r,s in zip(C,a["ranks"],f["ranks"],m["ranks"]):
    t = "" if r<=20 else "   <-- still out"
    print(f"  {x['file']+'::'+x['qname']:42s} {p:>6} {r:>6} {s:>6}{t}")
