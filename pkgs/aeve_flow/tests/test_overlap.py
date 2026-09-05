"""The overlap engine returns the right verdict for each class — including,
crucially, that it CATCHES a value bug (row==7 vs 0) a shape-only graph misses,
and that it says UNCHECKABLE instead of guessing when it can't decide."""
from aeve_flow.cpg import build_cpg
from aeve_flow.intent import load_intent
from aeve_flow.overlap import overlap, OK, VALUE_DIVERGENCE, MISSING, UNCHECKABLE


def _verdicts(source, intent_dict):
    g = build_cpg(source)
    rep = overlap(load_intent(intent_dict), g.flatten())
    return {f.expectation_id: f for f in rep.findings}


def test_value_divergence_caught():
    src = "def f(row):\n    if row == 7:\n        pass\n"
    intent = {"requirement": "promote at row 0", "language": "python",
              "expectations": [{"id": "r", "kind": "branch",
                                "match": {"left": "row", "op": "=="},
                                "expect": {"right": "0"}, "severity": "logic"}]}
    f = _verdicts(src, intent)["r"]
    assert f.verdict == VALUE_DIVERGENCE
    assert f.expected == "0" and f.actual == "7"        # points at the exact wrong value


def test_correct_value_is_ok():
    src = "def f(row):\n    if row == 0:\n        pass\n"
    intent = {"requirement": "", "language": "python",
              "expectations": [{"id": "r", "kind": "branch",
                                "match": {"left": "row", "op": "=="},
                                "expect": {"right": "0"}, "severity": "logic"}]}
    assert _verdicts(src, intent)["r"].verdict == OK


def test_missing_structural():
    src = "def f():\n    pass\n"
    intent = {"requirement": "", "language": "python",
              "expectations": [{"id": "n", "kind": "call",
                                "match": {"callee": "send_email"},
                                "expect": {}, "severity": "structure"}]}
    assert _verdicts(src, intent)["n"].verdict == MISSING


def test_uncheckable_when_no_concrete_value():
    # call exists, but the intent's concern is a semantic/value property the flat
    # graph can't resolve from arg text -> UNCHECKABLE, not a false OK/alarm.
    src = "def f(p):\n    choose_piece(p)\n"
    intent = {"requirement": "", "language": "python",
              "expectations": [{"id": "d", "kind": "call",
                                "match": {"callee": "choose_piece"},
                                "expect": {}, "severity": "logic"}]}
    assert _verdicts(src, intent)["d"].verdict == UNCHECKABLE


def test_call_arg_value_divergence():
    src = "def f(user, admin):\n    send_email(admin.email)\n"
    intent = {"requirement": "", "language": "python",
              "expectations": [{"id": "to", "kind": "call",
                                "match": {"callee": "send_email"},
                                "expect": {"arg_index": 0, "arg": "user.email"},
                                "severity": "logic"}]}
    f = _verdicts(src, intent)["to"]
    assert f.verdict == VALUE_DIVERGENCE and f.actual == "admin.email"


def test_wrong_operator_is_divergence():
    src = "def f(x):\n    if x > 5:\n        pass\n"
    intent = {"requirement": "", "language": "python",
              "expectations": [{"id": "op", "kind": "branch",
                                "match": {"left": "x"},
                                "expect": {"op": ">=", "right": "5"},
                                "severity": "logic"}]}
    assert _verdicts(src, intent)["op"].verdict == VALUE_DIVERGENCE


if __name__ == "__main__":
    for fn in (test_value_divergence_caught, test_correct_value_is_ok,
               test_missing_structural, test_uncheckable_when_no_concrete_value,
               test_call_arg_value_divergence, test_wrong_operator_is_divergence):
        fn()
    print("OK test_overlap")
