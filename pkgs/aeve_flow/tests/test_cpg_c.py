"""C frontend: same graph shape from C, with scope + spans, so overlap and the
C editor work unchanged. Uses the generic tree-sitter frontend (cpg_ts) which
supersedes the old hand-written cpg_c.
Skips cleanly if tree-sitter isn't installed."""
import pytest

pytest.importorskip("tree_sitter_language_pack")

from aeve_flow.cpg_ts import build_cpg_ts
from aeve_flow.intent import load_intent
from aeve_flow.overlap import overlap, VALUE_DIVERGENCE
from aeve_flow.safe_edit import safe_apply_ts

SRC = (
    "int sum_first(int *a, int n) {\n"
    "    int total = 0;\n"
    "    for (int i = 0; i <= n; i++) {\n"
    "        total += a[i];\n"
    "    }\n"
    "    return total;\n"
    "}\n"
)


def test_scoped_compare_and_span():
    root = build_cpg_ts(SRC, "c")
    node = root.find_by_path("module/sum_first/loop@3/cond")
    assert node is not None and node.op == "<=" and node.left == "i" and node.right == "n"
    # byte-precise span must point exactly at the compare text
    sb = SRC.encode("utf-8")
    assert sb[node.byte_start:node.byte_end].decode("utf-8") == "i <= n"


def test_overlay_catches_operator_on_c():
    root = build_cpg_ts(SRC, "c")
    intent = load_intent({"requirement": "", "language": "c",
                          "expectations": [{"id": "b", "kind": "compare",
                                            "match": {"scope": "sum_first", "left": "i"},
                                            "expect": {"op": "<"}, "severity": "logic"}]})
    f = overlap(intent, root.flatten()).findings[0]
    assert f.verdict == VALUE_DIVERGENCE and f.expected == "<" and f.actual == "<="


def test_safe_apply_c_fixes_and_validates():
    root = build_cpg_ts(SRC, "c")
    node = root.find_by_path("module/sum_first/loop@3/cond")
    res = safe_apply_ts(SRC, node, "i < n", "c")
    assert res.applied and "for (int i = 0; i < n; i++)" in res.new_source


def test_safe_apply_c_rejects_invalid():
    root = build_cpg_ts(SRC, "c")
    node = root.find_by_path("module/sum_first/loop@3/cond")
    res = safe_apply_ts(SRC, node, "i < n)", "c")     # stray paren -> invalid C
    assert not res.applied and res.new_source == SRC


if __name__ == "__main__":
    for fn in (test_scoped_compare_and_span, test_overlay_catches_operator_on_c,
               test_safe_apply_c_fixes_and_validates, test_safe_apply_c_rejects_invalid):
        fn()
    print("OK test_cpg_c")
