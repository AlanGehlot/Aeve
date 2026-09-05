"""
SIMULATION 3 — C support + the sanitizer as the oracle for the low-level class.

The graph now parses C (cpg_c.py, via tree-sitter). Two real compiled+run cases
show the honest boundary:

  A. array_sum_buggy.c — an off-by-one loop guard `i <= n`. It has a VALUE
     signal, so the OVERLAY localizes it, the deterministic safe-edit fixes it,
     and ASan confirms clean after. (ASan also catches it before — same bug,
     both detectors.)

  B. uaf_buggy.c — a use-after-free. No value signal, no missing/extra call;
     the code is structurally identical to correct code. The OVERLAY is BLIND
     (it even confirms the free call is present — green). Only ASan catches it,
     with the exact file:line. That is the localization the fixer would need.

Bug classes route to different detectors: structural/value -> overlay,
memory/UB -> sanitizer. This run proves both on real, compiled, executed C.

Run:  python run_c.py     (needs gcc with -fsanitize=address,undefined)
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(HERE))

from aeve_flow.cpg import outline
from aeve_flow.cpg_ts import build_cpg_ts            # generic frontend (superseded hand-written cpg_c.py)
from aeve_flow.intent import load_intent
from aeve_flow.overlap import overlap, VALUE_DIVERGENCE, OK
from aeve_flow.safe_edit import safe_apply_c, corrected_text_for

CDIR = os.path.join(HERE, "examples", "c")


def rule(t):
    print("\n" + "=" * 72 + f"\n{t}\n" + "=" * 72)


def compile_and_run(source: str, name: str):
    d = tempfile.mkdtemp()
    cpath = os.path.join(d, name + ".c")
    binp = os.path.join(d, name)
    open(cpath, "w").write(source)
    cc = subprocess.run(["gcc", "-fsanitize=address,undefined", "-g", "-O0",
                         "-o", binp, cpath], capture_output=True, text=True)
    if cc.returncode != 0:
        return {"compiled": False, "err": cc.stderr.strip()}
    run = subprocess.run([binp], capture_output=True, text=True,
                         env={**os.environ, "ASAN_OPTIONS": "detect_leaks=0"})
    report = None
    for line in (run.stderr or "").splitlines():
        s = line.strip()
        if ("AddressSanitizer" in s or "runtime error" in s) and "ERROR" in s.upper() or \
           "heap-buffer-overflow" in s or "heap-use-after-free" in s:
            report = s
            break
    return {"compiled": True, "stdout": run.stdout.strip(), "sanitizer": report,
            "clean": report is None and run.returncode == 0}


def overflow_case():
    rule("CASE A — off-by-one loop guard (overlay CAN see it; ASan confirms)")
    src = open(os.path.join(CDIR, "array_sum_buggy.c")).read()
    root = build_cpg_ts(src, "c")
    print("graph (C, via tree-sitter):")
    print(outline(root))

    report = overlap(load_intent(os.path.join(CDIR, "intent_array_sum.json")), root.flatten())
    print("\noverlay:", report.summary())
    for f in report.findings:
        print("  ", f)

    before = compile_and_run(src, "as_buggy")
    print("\nASan on buggy   :", before.get("sanitizer") or before)

    div = [f for f in report.divergences if f.verdict == VALUE_DIVERGENCE]
    if not div:
        print("no value divergence — unexpected")
        return
    f = div[0]
    node = root.find_by_path(f.path)
    fixed_text = corrected_text_for(f, node)
    res = safe_apply_c(src, node, fixed_text)
    print("\ndeterministic fix:", res.reason if res.applied else f"REJECTED: {res.reason}")
    if res.applied:
        after = compile_and_run(res.new_source, "as_fixed")
        print("ASan on fixed   :", "clean, output", repr(after.get("stdout")) if after.get("clean")
              else after.get("sanitizer") or after)


def uaf_case():
    rule("CASE B — use-after-free (overlay BLIND; only ASan sees it)")
    src = open(os.path.join(CDIR, "uaf_buggy.c")).read()
    root = build_cpg_ts(src, "c")
    report = overlap(load_intent(os.path.join(CDIR, "intent_uaf.json")), root.flatten())
    print("overlay:", report.summary(), " <- green: it confirms free() is present")
    for f in report.findings:
        print("  ", f)
    print("  (the overlay cannot see that free happens BEFORE the read — lifetime")
    print("   is not an intent-vs-code property. It reports OK on broken code.)")

    asan = compile_and_run(src, "uaf")
    print("\nASan on buggy   :", asan.get("sanitizer") or asan)
    print("  -> the sanitizer catches what the overlay cannot, with file:line —")
    print("     that is the localization a fixer would consume for this class.")


def main():
    overflow_case()
    uaf_case()
    rule("SCOREBOARD")
    print("  structural / value bug  -> OVERLAY localizes  (fixed deterministically here)")
    print("  memory / lifetime / UB  -> SANITIZER localizes (overlay is blind, by design)")
    print("  Same tool, two oracles, routed by bug class. C is now a supported frontend;")
    print("  the overlap and editor never changed — only the parser did.")


if __name__ == "__main__":
    main()
