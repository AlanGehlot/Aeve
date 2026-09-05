"""The hierarchical graph: scopes nest, variables are scoped, nodes are
path-addressable and carry precise spans + verbatim text, and nothing is emitted
twice."""
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from aeve_flow import cpg

SRC = '''\
def outer(a, b):
    if a == 3:
        return foo(a)
    x = a + b
    return x

def other(x):
    while x < 10:
        x = x + 1
    return x
'''


def _build():
    return cpg.build_cpg(SRC)


def test_scopes_are_separate():
    root = _build()
    names = {b.name for b in root.walk()}
    assert {"module", "outer", "other"} <= names
    outer = next(b for b in root.walk() if b.name == "outer")
    other = next(b for b in root.walk() if b.name == "other")
    # `x` is a distinct variable in each scope
    assert "x" in outer.variables and "x" in other.variables
    assert outer.variables["x"].scope != other.variables["x"].scope


def test_paths_unique_and_addressable():
    root = _build()
    paths = [n.path for n in root.flatten()]
    assert len(paths) == len(set(paths)), f"duplicate node paths: {[p for p,c in Counter(paths).items() if c>1]}"
    node = root.find_by_path("module/outer/if@2/cond")
    assert node is not None and node.op == "==" and node.left == "a" and node.right == "3"


def test_values_verbatim_and_spanned():
    root = _build()
    w = root.find_by_path("module/other/while@8/cond")
    assert w.raw == "x < 10" and w.op == "<"
    # span must point exactly at the compare text
    lines = SRC.splitlines(keepends=True)
    start = sum(len(l) for l in lines[:w.line - 1]) + w.col
    end = sum(len(l) for l in lines[:w.end_line - 1]) + w.end_col
    assert SRC[start:end] == "x < 10"


def test_calls_and_scope_field():
    root = _build()
    calls = [n for n in root.flatten() if n.kind == "call"]
    assert any(c.callee == "foo" and c.scope == "module/outer" for c in calls)


if __name__ == "__main__":
    for fn in (test_scopes_are_separate, test_paths_unique_and_addressable,
               test_values_verbatim_and_spanned, test_calls_and_scope_field):
        fn()
    print("OK test_cpg")
