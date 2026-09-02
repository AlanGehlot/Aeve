import io, contextlib, statistics, json, why

rows = []
for c in why.CASES:
    b = io.StringIO()
    with contextlib.redirect_stdout(b):
        r = why.one(c["id"], show=10)
    if not r:
        continue
    t = r["tgt"]
    tops = r["top"]
    rows.append(dict(cid=c["id"], at=r["at"], n=r["n"],
                     t_w=t["w"], t_odd=t["odd"], t_len=len(t["seq"]),
                     top_w=[x["w"] for x in tops], top_odd=[x["odd"] for x in tops],
                     top_len=[len(x["seq"]) for x in tops]))

print(f"  {'case':>5} {'rank':>6} {'lines':>6} | {'TRUE LINE':>28} | {'THE 10 THAT BEAT IT':>30}")
print(f"  {'':5} {'':6} {'':6} | {'w':>6} {'odd':>7} {'len':>5} {'%odd':>6} | "
      f"{'w':>6} {'odd':>7} {'len':>5} {'%odd':>6}")
print("  " + "-" * 96)
for r in rows:
    tw, to = r["t_w"], r["t_odd"]
    tp = 3*to/(tw+3*to)*100 if (tw+3*to) else 0
    mw, mo, ml = statistics.mean(r["top_w"]), statistics.mean(r["top_odd"]), statistics.mean(r["top_len"])
    mp = 3*mo/(mw+3*mo)*100 if (mw+3*mo) else 0
    print(f"  {r['cid']:5d} {r['at']:6d} {r['n']:6d} | {tw:6.2f} {to:7.2f} {r['t_len']:5d} {tp:5.0f}% | "
          f"{mw:6.2f} {mo:7.2f} {ml:5.0f} {mp:5.0f}%")

print("\n  MEANS")
print(f"    true line : w {statistics.mean([r['t_w'] for r in rows]):.2f}"
      f"   odd {statistics.mean([r['t_odd'] for r in rows]):6.2f}"
      f"   len {statistics.mean([r['t_len'] for r in rows]):5.1f}")
aw=[x for r in rows for x in r['top_w']]; ao=[x for r in rows for x in r['top_odd']]
al=[x for r in rows for x in r['top_len']]
print(f"    winners   : w {statistics.mean(aw):.2f}   odd {statistics.mean(ao):6.2f}"
      f"   len {statistics.mean(al):5.1f}")
print(f"\n    share of the WINNERS' score that is oddity, not query match: "
      f"{3*statistics.mean(ao)/(statistics.mean(aw)+3*statistics.mean(ao))*100:.1f}%")
print(f"    winners beat the true line on QUERY MATCH (w) in "
      f"{sum(1 for r in rows for x in r['top_w'] if x > r['t_w'])}/{len(aw)} pairs")
json.dump(rows, open("agg.json","w"), indent=1, default=float)
