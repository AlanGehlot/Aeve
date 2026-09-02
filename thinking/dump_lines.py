"""Every line phase 1 generates, per case, in the order it generates them."""
import contextlib, io, json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "thinking"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rig, best_cn, c2e_web, web_locator as WL

CFG = dict(best_cn.BEST); CFG.update(walk_w=2.0, walk_mode="pred", walk_n=10)
OUT = sys.argv[1] if len(sys.argv) > 1 else "generated_lines.md"
CAP = int(os.environ.get("DUMP_CAP", "0"))          # 0 = all


def src_of(path, cache={}):
    v = cache.get(path)
    if v is None:
        try:
            v = open(path, encoding="utf-8", errors="replace").read().splitlines()
        except OSError:
            v = []
        cache[path] = v
    return v


def main():
    web = WL._web(rig.ROOT)
    rows_by_case = {}
    orig = c2e_web.Web.compose
    def spy(self, landed, **kw):
        r = orig(self, landed, **kw)
        rows_by_case[spy.cur] = r
        return r
    c2e_web.Web.compose = spy

    out = [f"# Generated lines — phase 1",
           "",
           f"- corpus: `{rig.ROOT}`",
           f"- cases: {len(rig.CASES)}",
           f"- config: `{ {k: v for k, v in CFG.items() if k != 'drop_w'} }`",
           "",
           "Every line `compose` admitted, in score order. `w` is the query match,",
           "`odd` the corpus-disagreement term. The planted line is marked **<<< BUG**.",
           "", "---", ""]

    for c in rig.CASES:
        i = c["id"]
        spy.cur = i
        e = rig.DIRS.get(str(i)) or {}
        rig.STATE.clear(); rig.STATE.update(CFG)
        rig.STATE["_n"] = []
        c2e_web.LINK_W = CFG.get("link_w") or 0.0
        dirs = list(e.get("dirs") or ())
        if CFG.get("gate_defs"):
            dirs = dirs + rig._gate_dirs(rig.SYMP[i])
        b = io.StringIO()
        with contextlib.redirect_stdout(b):
            WL.candidate_functions(rig.ROOT, rig.SYMP[i], dirs=dirs,
                                   prefer=list(e.get("prefer") or ()))
        rows = rows_by_case.get(i) or []
        want_file = os.path.join(rig.ROOT, *c["file"].split("/"))
        out.append(f"## Case {i} — `{c['file']}::{c['qname']}` (line {c['line']}, {c['kind']})")
        out.append("")
        out.append(f"> {rig.SYMP[i]}")
        out.append("")
        out.append(f"{len(rows):,} lines generated"
                   + (f", showing the first {CAP:,}" if CAP and len(rows) > CAP else ""))
        out.append("")
        out.append("```")
        out.append(f"{'#':>6}  {'score':>8} {'w':>7} {'odd':>6}  location")
        shown = rows if not CAP else rows[:CAP]
        for k, (sc, w, odd, why, fi, li, nh) in enumerate(shown, 1):
            rel = os.path.relpath(web.files[fi], rig.ROOT).replace(os.sep, "/")
            text = ""
            s = src_of(web.files[fi])
            if 0 <= li < len(s):
                text = s[li].strip()
            mark = ""
            if os.path.abspath(web.files[fi]) == os.path.abspath(want_file) and \
               li in (c["line"] - 1, c["line"]):
                mark = "   <<< BUG"
            out.append(f"{k:>6}  {sc:8.2f} {w:7.2f} {odd:6.2f}  {rel}:{li+1}{mark}")
            if text:
                out.append(f"{'':>6}  {text[:150]}")
        out.append("```")
        out.append("")

    open(OUT, "w", encoding="utf-8").write("\n".join(out))
    print(f"  wrote {OUT}  ({os.path.getsize(OUT)/1e6:.1f} MB)")


if __name__ == "__main__":
    main()
