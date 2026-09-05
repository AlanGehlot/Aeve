"""End-to-end: the example file + intent flow through parse -> overlap -> plan ->
fix with the MockLLM, and the pieces line up. Green here means the WIRING is
correct; only model quality is left unverified (that's what the real models and
the runtime test cover)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from aeve_flow.flow import run_flow
from aeve_flow.intent import load_intent
from aeve_flow.overlap import OK, VALUE_DIVERGENCE, MISSING, UNCHECKABLE

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def _load_example():
    with open(os.path.join(ROOT, "examples", "buggy_promote.py")) as f:
        src = f.read()
    intent = load_intent(os.path.join(ROOT, "examples", "intent_promote.json"))
    return src, intent


def test_all_four_verdicts_present():
    src, intent = _load_example()
    result = run_flow(src, intent)
    verds = {f.expectation_id: f.verdict for f in result.report.findings}
    assert verds["log-present"] == OK
    assert verds["promo-row"] == VALUE_DIVERGENCE
    assert verds["default-queen"] == UNCHECKABLE
    assert verds["notify-on-promote"] == MISSING


def test_divergences_become_tasks_and_fixes():
    src, intent = _load_example()
    result = run_flow(src, intent)
    # exactly the two divergences (value + missing) become tasks
    ids = {t.finding_id for t in result.tasks}
    assert ids == {"promo-row", "notify-on-promote"}
    assert len(result.fixes) == len(result.tasks)


def test_value_fix_carries_the_corrected_value():
    src, intent = _load_example()
    result = run_flow(src, intent)
    fix_for = {t.finding_id: fx for t, fx in zip(result.tasks, result.fixes)}
    # the small model applies the value the big model pinned: 0
    assert "0" in fix_for["promo-row"]


def test_uncheckable_is_handed_to_runtime_test():
    src, intent = _load_example()
    result = run_flow(src, intent)
    deferred = {f.expectation_id for f in result.unresolved_by_static}
    assert "default-queen" in deferred          # not silently passed, not fixed


def test_clean_intent_yields_no_tasks():
    src = "def f(row):\n    if row == 0:\n        pass\n"
    intent = {"requirement": "", "language": "python",
              "expectations": [{"id": "r", "kind": "branch",
                                "match": {"left": "row", "op": "=="},
                                "expect": {"right": "0"}, "severity": "logic"}]}
    result = run_flow(src, intent)
    assert result.report.clean and result.tasks == []


if __name__ == "__main__":
    for fn in (test_all_four_verdicts_present, test_divergences_become_tasks_and_fixes,
               test_value_fix_carries_the_corrected_value,
               test_uncheckable_is_handed_to_runtime_test,
               test_clean_intent_yields_no_tasks):
        fn()
    print("OK test_flow")
