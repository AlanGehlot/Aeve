"""The strict editor — the safety spine. These tests assert it will NOT corrupt
a file: a valid value fix is applied and validated, and everything else is
rejected with the original returned untouched."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from aeve_flow import cpg
from aeve_flow.safe_edit import safe_apply, safe_insert, corrected_text_for
from aeve_flow.overlap import Finding, VALUE_DIVERGENCE
from aeve_flow.canon import CALL

INS_SRC = "def r(user):\n    log_event('x')\n    return user\n"


def _call_anchor():
    root = cpg.build_cpg(INS_SRC)
    return next(n for n in root.flatten() if n.kind == "call" and n.callee == "log_event")

SRC = "def f(x):\n    while x < 10:\n        x = x + 1\n    return x\n"


def _node(path="module/f/while@2/cond"):
    return cpg.build_cpg(SRC).find_by_path(path)


def test_valid_operator_fix_applies_and_validates():
    res = safe_apply(SRC, _node(), "x <= 10")
    assert res.applied
    assert "while x <= 10:" in res.new_source
    import ast
    ast.parse(res.new_source)                     # still parses


def test_reject_edit_that_breaks_parse():
    res = safe_apply(SRC, _node(), "x < 10 10")   # -> `while x < 10 10:` is a SyntaxError
    assert not res.applied and "not parse" in res.reason
    assert res.new_source == SRC                   # original untouched


def test_reject_span_mismatch_from_stale_graph():
    node = _node()
    node.raw = "x < 999"                            # pretend the graph is stale
    res = safe_apply(SRC, node, "x <= 999")
    assert not res.applied and "span mismatch" in res.reason
    assert res.new_source == SRC


def test_reject_structure_changing_edit():
    # an edit that parses but adds a statement must be refused (value fixes never
    # change structure). Inject a statement via a newline at the compare span.
    res = safe_apply(SRC, _node(), "x < 10:\n        import os\n    while True")
    assert not res.applied
    assert res.new_source == SRC


def test_noop_is_not_applied():
    res = safe_apply(SRC, _node(), "x < 10")
    assert not res.applied and "no-op" in res.reason


def test_corrected_text_operator_and_right():
    node = _node()
    op_fix = corrected_text_for(Finding("id", VALUE_DIVERGENCE, "logic", expected="<="), node)
    assert op_fix == "x <= 10"
    right_fix = corrected_text_for(Finding("id", VALUE_DIVERGENCE, "logic", expected="0"), node)
    assert right_fix == "x < 0"


def test_corrected_text_none_for_non_compare():
    from aeve_flow.canon import Construct
    call = Construct(kind=CALL, callee="send_email", args=["admin.email"])
    assert corrected_text_for(Finding("id", VALUE_DIVERGENCE, "structure", expected="user.email"), call) is None


# ---- safe_insert (generated / missing code) ----
def test_insert_adds_one_statement_and_parses():
    res = safe_insert(INS_SRC, _call_anchor(), "notify(user.email)")
    assert res.applied and "notify(user.email)" in res.new_source
    import ast
    ast.parse(res.new_source)


def test_insert_rejects_a_definition():
    res = safe_insert(INS_SRC, _call_anchor(), "def sneaky():\n    pass")
    assert not res.applied and res.new_source == INS_SRC


def test_insert_rejects_extra_statements():
    res = safe_insert(INS_SRC, _call_anchor(), "a = 1\nb = 2", expect_stmts=1)
    assert not res.applied and "expected +1" in res.reason
    assert res.new_source == INS_SRC


def test_insert_rejects_unparseable():
    res = safe_insert(INS_SRC, _call_anchor(), "notify(user.email")   # unbalanced
    assert not res.applied and "not parse" in res.reason
    assert res.new_source == INS_SRC


if __name__ == "__main__":
    for fn in (test_valid_operator_fix_applies_and_validates, test_reject_edit_that_breaks_parse,
               test_reject_span_mismatch_from_stale_graph, test_reject_structure_changing_edit,
               test_noop_is_not_applied, test_corrected_text_operator_and_right,
               test_corrected_text_none_for_non_compare,
               test_insert_adds_one_statement_and_parses, test_insert_rejects_a_definition,
               test_insert_rejects_extra_statements, test_insert_rejects_unparseable):
        fn()
    print("OK test_safe_edit")
