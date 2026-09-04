"""Score an L2D stage against key.json / key_lines.json.

    python score_l2d.py <stage>            # file rank in the local pool
    python score_l2d.py <stage> <p2_reply.json> <p2_prompt.txt> [<tree_reply.json>]

The gold key is read HERE and nowhere else. `cases50.json` carries
`__UNKNOWN__` on purpose so no stage can read the answer.
"""
import json, os, sys, statistics
HERE = os.path.dirname(os.path.abspath(__file__))
KEY = {int(b["bug"]) - 1: b["file"] for b in json.load(open(f"{HERE}/key.json"))}
KL = {int(k) - 1: v for k, v in json.load(open(f"{HERE}/key_lines.json")).items()}
sys.path.insert(0, HERE)
import assemble


def file_rank(order, want):
    for n, k in enumerate(order):
        rel = k.split("::", 1)[0].replace("\\", "/")
        if rel == want or rel.endswith("/" + want):
            return n + 1
    return 0


def pool_table(stage):
    ext = assemble.load(stage)
    rows = []
    for i in sorted(ext):
        r = file_rank(ext[i]["order"], KEY[i])
        rows.append((i, KEY[i], r))
    ranks = [r if r else 10 ** 4 for _, _, r in rows]
    present = sum(1 for r in ranks if r < 10 ** 4)
    print(f"stage {stage}: present {present}/{len(rows)}  "
          f"median {statistics.median(ranks):.1f}  "
          f"top-10 {sum(1 for r in ranks if r <= 10)}/{len(rows)}  "
          f"top-20 {sum(1 for r in ranks if r <= 20)}/{len(rows)}  "
          f"sum {sum(min(r, 400) for r in ranks)}")
    return dict((i, r) for i, _, r in rows)


def final_table(stage, p2_reply, p2_prompt, tree_reply=None):
    ext = assemble.load(stage)
    r2 = assemble.reply(p2_reply) or {}
    r1 = assemble.reply(tree_reply) if tree_reply else {}
    pf = assemble.prompt_files(p2_prompt)
    n = len(ext); fok = lok = conf = confok = short = oop = also_ok = 0
    for i in sorted(ext):
        bl = assemble.bugs_of(r2.get(str(i)) or {})
        g = bl[0] if bl else {}
        mf = str(g.get("file", "")).replace("\\", "/")
        base = os.path.basename(mf)
        want = KEY[i]
        if mf and base not in pf.get(i, set()):
            oop += 1
            mf = ""
        f_ok = bool(mf) and (mf == want or mf.endswith("/" + want))
        try:
            ln = int(g.get("line", -10 ** 6))
        except Exception:
            ln = -10 ** 6
        l_ok = f_ok and any(abs(ln - x) <= 1 for x in KL[i]["lines"])
        c = bool(g.get("confirmed"))
        fok += f_ok; lok += l_ok; conf += c; confok += (c and f_ok)
        got1 = r1.get(str(i)) or []
        s = any(k.split("::", 1)[0].endswith(want) for k in got1)
        short += s
        #: LENIENT: the gold line named as a SECOND or later bug. Reported
        #: separately, never added to the strict FILE/LINE numbers.
        a_ok = False
        for a in bl[1:]:
            af = str(a.get("file", "")).replace("\\", "/")
            try:
                al = int(a.get("line", -10 ** 6))
            except Exception:
                continue
            if (af == want or af.endswith("/" + want)) and any(abs(al - x) <= 1 for x in KL[i]["lines"]):
                a_ok = True
        also_ok += (a_ok and not l_ok)
        print(f"  {i:>2} {want:<22} said {mf or '-'}:{g.get('line', '-')}"
              f"  {'FILE' if f_ok else '    '} {'LINE' if l_ok else '    '}"
              f"  {'conf' if c else '    '}  {'tree' if s else '    '}"
              f"  {'2nd+' if a_ok else ''}  ({len(bl)} bugs)")
    print(f"\n  tree pass shortlisted it   {short}/{n}")
    print(f"  FILE (Hit@1)               {fok}/{n}   {fok / n:.0%}")
    print(f"  LINE (+-1)                 {lok}/{n}   {lok / n:.0%}")
    print(f"  confirmed                  {conf}/{n}, right on file {confok}/{conf if conf else 1}")
    print(f"  out-of-prompt answers      {oop}  (discarded)")
    print(f"  gold line only as 2nd+ bug {also_ok}  (not counted above)")
    try:
        t = open(p2_prompt, encoding="utf-8", errors="replace").read()
        print(f"  pass-2 prompt              {len(t) // 4:,} tokens for {n} cases "
              f"(~{len(t) // 4 // max(1, n):,}/case)")
    except OSError:
        pass


if __name__ == "__main__":
    if len(sys.argv) == 2:
        pool_table(sys.argv[1])
    else:
        final_table(sys.argv[1], sys.argv[2], sys.argv[3],
                    sys.argv[4] if len(sys.argv) > 4 else None)
