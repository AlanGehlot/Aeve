"""Recall@k at every stage, so it is visible WHERE a case is won or lost.

Three ranking opinions exist for the same pool and they are not the same
thing: the local ranker's, the fold's reordering of it, and pass 1's ten. A
single end number hides which one is carrying the result.
"""
import assemble as A, json, sys

SET = json.load(open("prompts/set.json"))
ext = {i: d for i, d in A.load("b").items() if i in SET}
p0 = A.reply("prompts/p0_reply.json") or {}
r1 = A.reply("prompts/p1_reply.json") or {}
pools = A.reorder(ext, p0)
KS = (1, 5, 10, 20, 50, 100, 400)
n = len(ext)


def at(order_of, k):
    return sum(1 for i, d in ext.items() if d["_want"] in order_of(i)[:k])


rows = [("local phase 1", lambda i: ext[i]["order"]),
        ("+ pass 0 fold", lambda i: pools[i]),
        ("+ pass 1 (10 max)", lambda i: (r1.get(str(i)) or []))]
w = max(len(r[0]) for r in rows)
print(f"  {'stage':<{w}} " + "".join(f"{('@'+str(k)):>7}" for k in KS))
for name, f in rows:
    print(f"  {name:<{w}} " + "".join(
        f"{at(f, k):>5}/{n}"[-7:] if True else "" for k in KS))
print()
print(f"  {'':<{w}} " + "".join(f"{('@'+str(k)):>7}" for k in KS))
for name, f in rows:
    print(f"  {name:<{w}} " + "".join(f"{at(f,k)/n:>6.0%} " for k in KS))
