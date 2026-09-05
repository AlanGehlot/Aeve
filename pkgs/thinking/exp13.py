import json, contextlib, io, rig
print(f"  {'variant':44s} {'pres':>8} {'lines':>7} {'med':>5} {'t1':>4} {'t5':>4} {'t10':>5} {'t20':>5}")
print("  " + "-" * 88)
R=[]
def go(label, **kw):
    b=io.StringIO()
    with contextlib.redirect_stdout(b): d=rig.run(label, **kw)
    print(f"  {label:44s} {d['presence']:>5}/20 {d['lines']:>7} {d['med']:>5} "
          f"{d['top1']:>4} {d['top5']:>4} {d['top10']:>5} {d['top20']:>5}", flush=True); R.append(d)
NB=dict(drop_w=(0.25,0.3,0.1))
go("A1 free points out, oddity as-is", **NB)
print("  -- free points out + length out of oddity ----------------------")
go("A1 + odd=max",   odd_reduce="max", **NB)
go("A1 + odd=mean",  odd_reduce="mean", **NB)
go("A1 + odd=rate x3", odd_reduce="rate", odd_k=3.0, **NB)
go("A1 + odd=rate x1", odd_reduce="rate", odd_k=1.0, **NB)
go("A1 + oddity OFF", odd_k=0.0, **NB)
print("  -- and length out of the collapse ------------------------------")
go("A1 + odd=rate x3 + func_p 0.5", odd_reduce="rate", odd_k=3.0, func_p=0.5, **NB)
go("A1 + odd=max     + func_p 0.5", odd_reduce="max", func_p=0.5, **NB)
go("A1 + odd=max     + func_p 1.0", odd_reduce="max", func_p=1.0, **NB)
go("baseline (leak check)")
json.dump(R, open("res13.json","w"), indent=1)
