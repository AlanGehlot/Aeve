"""The ones still out of reach, under the best measured config."""
import io, contextlib, os, json, sys, statistics
import audit, rig, best, linker
from c2e_web import tok_weight

IDS = json.load(open("still_out.json")) if os.path.isfile("still_out.json") else [9,10,11,14,15]
L = linker.build(rig.ROOT, verbose=False)

for cid in IDS:
    b = io.StringIO()
    with contextlib.redirect_stdout(b):
        r = audit.ledger(cid, show=1, **best.BEST)
    print(b.getvalue().rstrip())
    c = next(x for x in rig.CASES if x["id"] == cid)
    key = f'{c["file"]}::{c["qname"]}'
    ctx = L.context(key, hops=1)
    landed = r["landed"]
    reached = sorted((w for w in ctx if w in landed),
                     key=lambda w: -landed[w])
    print(f"      LINKER CONTEXT ({len(ctx)} names): {sorted(ctx)[:18]}")
    print(f"      of those, the query reached {len(reached)}: {reached[:12]}")
    print(f"      report words: {r['words']}")
