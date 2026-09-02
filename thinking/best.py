import json, contextlib, io, rig
NB=dict(drop_w=(0.25,0.3,0.1), odd_reduce="rate", odd_k=3.0)
BEST=dict(seam_under=True, seam_stem=True, name_w=2.0, prose_w=4.0,
          cn_w=0.9, ctx_w=2.0, ctx_hops=1, gate_defs=True, llm_w=1.0,
          #: THE MODEL SUPPLEMENTS THE CHAIN, IT DOES NOT REPLACE IT.
          #: Measured: 44% of the identifiers it returns are names the
          #: morphology/WordNet/ConceptNet chain never reached, and admitting
          #: ONLY those costs one case at top5 and nothing else (mean 8.25 ->
          #: 8.30, top10 17 either way). So it is an edge-filler, and it is
          #: wired as one -- without this it also RAISES names the chain
          #: already landed, to the weight of a word the user typed.
          llm_fill_only=True, **NB)
def q(l,**k):
    b=io.StringIO()
    with contextlib.redirect_stdout(b): return rig.run(l,**k)
if __name__ == "__main__":
    a=q("today"); b=q("best",**BEST); z=q("leak")
    print(f"  {'':34s} {'pres':>6} {'med':>5} {'t1':>4} {'t5':>4} {'t10':>5} {'t20':>5}")
    for lab,d in (("today",a),("full stack + linker",b),("today (leak check)",z)):
        print(f"  {lab:34s} {d['presence']:>3}/20 {d['med']:>5} {d['top1']:>4} "
              f"{d['top5']:>4} {d['top10']:>5} {d['top20']:>5}")
    C=json.load(open("inject/cases.json"))
    print(f"\n  {'case':42s} {'today':>6} {'best':>6}")
    out=[]
    for x,p,r in zip(C,a["ranks"],b["ranks"]):
        f = "   <-- OUT" if r>20 else ""
        print(f"  {x['file']+'::'+x['qname']:42s} {p:>6} {r:>6}{f}")
        if r>20: out.append(x["id"])
    print("\n  still out:", out)
    json.dump(out, open("still_out.json","w"))
