"""
SIMULATION 4 — the generic frontend on the HARDEST real file: CPython Python/ceval.c.

This is the honest stress test for the fallback design. ceval.c is ~3800 lines
of the most macro-dense C in CPython. We run the generic tree-sitter frontend
(cpg_ts.py, driven by lang_map.json) over it and report what it can and cannot
do — then inject a real bug and detect+fix it in place.

Findings (verified in the sandbox):
  * tree-sitter parses ceval.c near-cleanly (a handful of ERROR nodes in ~24k),
    because it treats macro invocations like Py_INCREF(x) as ordinary calls
    without expanding them. So the frontend extracts ~115 functions, ~380
    comparisons, ~960 calls — a lot of real structure from the worst file.
  * DETECT+FIX works on it: we invert a NULL-check (== -> !=, a real NULL-deref
    bug), the overlay localizes it, and safe_apply_c restores it — validated by
    "no NEW parse errors" (an absolute has_error check would wrongly reject every
    edit, since the file already carries benign macro quirks).
  * HONEST CEILING: many of those "calls" are macros the overlay sees as opaque
    — refcount (Py_INCREF/DECREF, ~110 of them), dispatch (DISPATCH/TARGET). It
    cannot check refcount BALANCE or macro-hidden control flow. Those bug classes
    need runtime detection (refleak tests / ASan), i.e. a full CPython build —
    which is exactly what the fallback punts to.

Get ceval.c:
    git clone --depth 1 --filter=blob:none --sparse https://github.com/python/cpython cp
    cd cp && git sparse-checkout set --no-cone /Python/ceval.c
Run:
    python run_ceval.py cp/Python/ceval.c
"""
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(HERE))

from aeve_flow import cpg_ts
from aeve_flow.intent import load_intent
from aeve_flow.overlap import overlap
from aeve_flow.safe_edit import safe_apply_c, corrected_text_for

_REFCOUNT = ("Py_INCREF", "Py_DECREF", "Py_XDECREF", "Py_XINCREF", "Py_CLEAR",
             "Py_NewRef", "Py_XNewRef", "_Py_INCREF", "_Py_DECREF")


def rule(t):
    print("\n" + "=" * 72 + f"\n{t}\n" + "=" * 72)


def main(path):
    if not os.path.exists(path):
        print(f"ceval.c not found at {path!r}. Fetch it:")
        print("  git clone --depth 1 --filter=blob:none --sparse "
              "https://github.com/python/cpython cp")
        print("  cd cp && git sparse-checkout set --no-cone /Python/ceval.c")
        print("  python run_ceval.py cp/Python/ceval.c")
        return

    orig = open(path, encoding="utf-8").read()

    rule("STEP 1 — generic frontend over real ceval.c (coverage + fallback)")
    g, ok, reason, cov = cpg_ts.build_graph_safe(orig, "c")
    print("trustworthy?    :", ok, "  |  reason:", reason)
    print("coverage        :", cov)
    calls = [n.callee for n in g.flatten() if n.kind == "call"]
    refcount = [c for c in calls if c.startswith(_REFCOUNT)]
    print(f"of {len(calls)} calls, {len(refcount)} are refcount MACROS the overlay "
          f"sees as opaque\n  -> it cannot check refcount balance; that class needs runtime (a CPython build).")

    rule("STEP 2 — inject a real bug: invert an allocation NULL-check (== -> !=)")
    lines = orig.splitlines(keepends=True)
    idx = next((i for i, l in enumerate(lines) if "if (seen == NULL)" in l), None)
    if idx is None:
        print("target line not found in this version; the technique is unchanged.")
        return
    lines[idx] = lines[idx].replace("seen == NULL", "seen != NULL", 1)
    buggy = "".join(lines)
    print(f"injected at line {idx+1}:  if (seen != NULL)   "
          f"(now bails on SUCCESS and derefs NULL on FAILURE)")

    rule("STEP 3 — detect with the overlay, fix with safe_apply_c")
    gb = cpg_ts.build_cpg_ts(buggy, "c")
    node = next((n for n in gb.flatten() if n.line == idx + 1 and n.kind in ("branch", "compare")), None)
    if node is None:
        print("node not extracted (would fall back to the normal agent here).")
        return
    intent = load_intent({"requirement": "the PySet_New result is an allocation "
                          "error check: seen == NULL", "language": "c",
                          "expectations": [{"id": "null-check", "kind": "branch",
                                            "match": {"path": node.path},
                                            "expect": {"op": "=="}, "severity": "logic"}]})
    f = overlap(intent, gb.flatten()).divergences[0]
    print("DETECT:", f, f"   [{node.scope}]")
    res = safe_apply_c(buggy, node, corrected_text_for(f, node))
    print("FIX   :", res.applied, "-", res.reason)
    if res.applied:
        print("line now:", res.new_source.splitlines()[idx].strip(),
              "  (restored; no new parse errors; only that span touched)")

    rule("BOTTOM LINE")
    print("  On the hardest real file: the frontend extracts real structure, the")
    print("  overlay DETECTS + FIXES a value/logic bug statically (no build), and it")
    print("  is honestly BLIND to the refcount/macro-semantic classes — which route")
    print("  to the runtime oracle (CPython + ASan/refleak) via the fallback.")


if __name__ == "__main__":
    p = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("CEVAL", "cp/Python/ceval.c")
    main(p)
