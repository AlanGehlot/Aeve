"""What a per-case model call would actually contain, and how big it is.

Two shapes:
  A  the whole project vocabulary once      (what the blind agent was given)
  B  the report + the top-50 candidates      (report + `file::func`, per case)
"""
import io, contextlib, json, os, statistics
import rig, best

def top50(n=50):
    out = {}
    for c in rig.CASES:
        i = c["id"]; e = rig.DIRS.get(str(i)) or {}
        rig.STATE.clear(); rig.STATE.update(best.BEST)
        rig.STATE["_n"] = []
        rig.STATE["_llm"] = (rig.LLM.get(str(i)) or ()) if best.BEST.get("llm_w") else ()
        import c2e_web, web_locator as WL
        c2e_web.LINK_W = best.BEST.get("link_w") or 0.0
        dirs = list(e.get("dirs") or ())
        if best.BEST.get("gate_defs"):
            dirs = dirs + rig._gate_dirs(rig.SYMP[i])
        cands, *_ = WL.candidate_functions(rig.ROOT, rig.SYMP[i], dirs=dirs,
                                           prefer=list(e.get("prefer") or ()))
        keys = [k.replace("\\", "/") for k, _ in
                sorted(cands.items(), key=lambda kv: -kv[1].get("score", 0.0))][:n]
        out[i] = keys
    return out

HEAD = ("A user reported a bug. Below are candidate functions from the "
        "project, as file::function. Which are most likely to contain it? "
        "Return at most 8, most likely first, as a JSON list of the exact "
        "strings given.\n\nREPORT: ")

if __name__ == "__main__":
    b = io.StringIO()
    with contextlib.redirect_stdout(b):
        t = top50()
    json.dump({str(k): v for k, v in t.items()}, open("top50.json", "w"), indent=1)
    sizes = []
    for i, keys in t.items():
        p = HEAD + rig.SYMP[i] + "\n\nCANDIDATES:\n" + "\n".join(keys)
        sizes.append(len(p))
    print(f"  SHAPE B -- report + top-50 candidates, per case")
    print(f"    chars: mean {statistics.mean(sizes):,.0f}  min {min(sizes):,}  max {max(sizes):,}")
    print(f"    chars for all 20: {sum(sizes):,}")
    v = open("vocab_list.txt").read(); s = open("symptoms_only.txt").read()
    print(f"\n  SHAPE A -- whole project vocabulary (what the blind agent got)")
    print(f"    vocab_list.txt {len(v):,} chars (2,938 identifiers)")
    print(f"    20 symptoms    {len(s):,} chars")
    print(f"    one call for all 20: {len(v)+len(s):,} chars")
    print(f"    if sent per case:    {(len(v)+len(s)//20)*20:,} chars")
    # a sample, so the shape is concrete
    i = 15
    print(f"\n  sample payload, case {i} (first 12 candidate lines):")
    print("    " + (HEAD + rig.SYMP[i]).replace("\n", "\n    ")[:300])
    for k in t[i][:12]:
        print("      " + k)
