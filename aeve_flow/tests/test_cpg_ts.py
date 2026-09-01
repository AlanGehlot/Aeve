"""Generic tree-sitter frontend: one extractor, many languages from config;
byte-precise spans (unicode-correct edits); fallback signal; validated extend-tool.
Skips cleanly if tree-sitter isn't installed."""
import os
import sys

import pytest

pytest.importorskip("tree_sitter_language_pack")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from aeve_flow import cpg_ts
from aeve_flow import extend_map
from aeve_flow.intent import load_intent
from aeve_flow.overlap import overlap, VALUE_DIVERGENCE
from aeve_flow.safe_edit import safe_apply_ts


def test_c_and_python_and_js_from_one_extractor():
    c = cpg_ts.build_cpg_ts("int f(int n){ for(int i=0;i<=n;i++){ g(i); } return 0; }", "c")
    assert any(n.op == "<=" and n.left == "i" for n in c.flatten() if n.kind == "compare")
    # python uses comparison_operator, not binary_expression — config handles it
    py = cpg_ts.build_cpg_ts("def f(row):\n    if row == 7:\n        h(row)\n", "python")
    assert any(n.op == "==" and n.left == "row" for n in py.flatten() if n.kind == "branch")
    js = cpg_ts.build_cpg_ts("function f(x){ if (x === 1){ y(); } }", "javascript")
    assert any(n.op == "===" for n in js.flatten() if n.kind == "branch")


def test_overlay_on_c_via_generic_frontend():
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "examples", "c", "array_sum_buggy.c")).read()
    g, ok, reason, cov = cpg_ts.build_graph_safe(src, "c")
    assert ok and cov["constructs"] > 0
    intent = load_intent({"requirement": "", "language": "c",
                          "expectations": [{"id": "b", "kind": "compare",
                                            "match": {"scope": "sum_first", "left": "i"},
                                            "expect": {"op": "<"}, "severity": "logic"}]})
    assert overlap(intent, g.flatten()).findings[0].verdict == VALUE_DIVERGENCE


def test_fallback_when_nothing_extractable():
    g, ok, reason, cov = cpg_ts.build_graph_safe("/* just a comment */\n", "c")
    assert ok is False and "fall back" in reason


def test_byte_precise_edit_survives_unicode():
    # non-ASCII before the comparison: a char-offset editor would mis-slice.
    src = "int f(int n){ /* café ñ */ if (n <= 0) { return 0; } return n; }"
    g = cpg_ts.build_cpg_ts(src, "c")
    node = next(n for n in g.flatten() if n.kind == "branch" and n.left == "n")
    res = safe_apply_ts(src, node, "n < 0", "c")
    assert res.applied and "if (n < 0)" in res.new_source and "café ñ" in res.new_source


def test_extend_tool_accepts_valid_refuses_bogus():
    cpg_ts._MAP["languages"]["c"]["function"].remove("function_definition")
    ok, b, a, _ = extend_map.validate("c", "function", "function_definition",
                                      "int f(void){ return 0; }", expect_kind="function")
    cpg_ts._MAP["languages"]["c"]["function"].append("function_definition")
    assert ok and a > b
    bad, *_ = extend_map.validate("c", "call", "banana_expr", "int f(){ return g(); }")
    assert bad is False


if __name__ == "__main__":
    for fn in (test_c_and_python_and_js_from_one_extractor, test_overlay_on_c_via_generic_frontend,
               test_fallback_when_nothing_extractable, test_byte_precise_edit_survives_unicode,
               test_extend_tool_accepts_valid_refuses_bogus):
        fn()
    print("OK test_cpg_ts")
