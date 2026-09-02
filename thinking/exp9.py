import json, contextlib, io, rig
print(f"  {'variant':38s} {'pres':>8} {'lines':>7} {'med':>5} {'t1':>4} {'t5':>4} {'t10':>5} {'t20':>5}")
print("  " + "-" * 82)
R=[]
def go(label, **kw):
    b=io.StringIO()
    with contextlib.redirect_stdout(b): d=rig.run(label, **kw)
    print(f"  {label:38s} {d['presence']:>5}/20 {d['lines']:>7} {d['med']:>5} "
          f"{d['top1']:>4} {d['top5']:>4} {d['top10']:>5} {d['top20']:>5}", flush=True); R.append(d)
NB=dict(drop_w=(0.25,0.3,0.1))
go("baseline")
go("A1  no backoff widening", **NB)
go("G5  oddity / len x3", odd_norm="len", odd_k=3.0)
go("E1  LINK_W 2.0 + vocab", link_w=2.0, vocab=0)
go("A1 + G5", odd_norm="len", odd_k=3.0, **NB)
go("A1 + E1", link_w=2.0, vocab=0, **NB)
go("G5 + E1", odd_norm="len", odd_k=3.0, link_w=2.0, vocab=0)
go("A1 + G5 + E1", odd_norm="len", odd_k=3.0, link_w=2.0, vocab=0, **NB)
go("baseline (repeat, leak check)")
json.dump(R, open("res9.json","w"), indent=1)
