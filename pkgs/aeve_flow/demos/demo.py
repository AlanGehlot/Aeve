"""
End-to-end demo. Runs the whole pipeline on examples/buggy_promote.py against
examples/intent_promote.json with the MockLLM (no downloads needed):

    parse -> overlap -> big model breaks divergences into tasks -> small model writes fixes

Run:  python demo.py
"""
import os

from aeve_flow.flow import run_flow
from aeve_flow.intent import load_intent
from aeve_flow.overlap import OK, VALUE_DIVERGENCE, MISSING, UNCHECKABLE

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def rule(title):
    print("\n" + "=" * 68)
    print(title)
    print("=" * 68)


def main():
    src_path = os.path.join(HERE, "examples", "buggy_promote.py")
    intent_path = os.path.join(HERE, "examples", "intent_promote.json")
    with open(src_path) as f:
        source = f.read()
    intent = load_intent(intent_path)

    rule("REQUIREMENT (what the big model was told the code must do)")
    print(intent.requirement)

    result = run_flow(source, intent)          # MockLLM drives both roles

    rule("STEP 1 — code normalized to the canonical graph")
    for c in result.code_graph.constructs:
        print("  ", c.short())

    rule("STEP 2 — overlap intent onto code   [" + result.report.summary() + "]")
    for f in result.report.findings:
        mark = {OK: "OK  ", VALUE_DIVERGENCE: "BUG ", MISSING: "MISS",
                UNCHECKABLE: "TEST"}[f.verdict]
        print(f"  [{mark}] {f}")

    print("\n  Reading of each verdict:")
    print("   OK   — the graph confirms it. no work.")
    print("   BUG  — VALUE_DIVERGENCE: caught a wrong value the graph CAN see. fix statically.")
    print("   MISS — a whole required construct is absent. add it.")
    print("   TEST — UNCHECKABLE: the graph can't settle this. hand to the runtime test.")
    print("          (this is the honest boundary — it does NOT pretend to know.)")

    rule("STEP 3 — big model breaks the divergences into small tasks")
    for t in result.tasks:
        print(f"  - ({t.finding_id}) {t.instruction}")

    rule("STEP 4 — small model writes a fix per task")
    for t, fix in zip(result.tasks, result.fixes):
        print(f"  # {t.finding_id}")
        for line in fix.splitlines():
            print(f"    {line}")

    rule("HAND-OFF — what static analysis refused to guess")
    if result.unresolved_by_static:
        for f in result.unresolved_by_static:
            print(f"  runtime test needed: {f.expectation_id} — {f.note}")
    else:
        print("  (nothing) — everything was decidable statically.")

    print()


if __name__ == "__main__":
    main()
