"""The python frontend normalizes to the canonical graph AND preserves leaf
values verbatim — the property the whole comparison rests on.

Migrated from the deleted code_graph.py to use cpg.build_cpg (the live
hierarchical frontend) + flatten()."""
from aeve_flow.cpg import build_cpg
from aeve_flow.canon import BRANCH, COMPARE, CALL, ASSIGN, RETURN


SRC = '''
def f(row, user):
    if row == 7:
        send_email(user.email, "hi")
    x = row + 1
    return x
'''


def _graph(src=SRC):
    """Build hierarchical CPG and flatten to a list of Constructs."""
    return build_cpg(src).flatten()


def test_branch_preserves_value_verbatim():
    constructs = _graph()
    br = [c for c in constructs if c.kind == BRANCH]
    assert len(br) == 1
    b = br[0]
    assert b.left == "row" and b.op == "==" and b.right == "7"   # NOT paraphrased


def test_call_captured_with_args():
    constructs = _graph()
    calls = {c.callee: c for c in constructs if c.kind == CALL}
    assert "send_email" in calls
    assert calls["send_email"].args[0] == "user.email"


def test_assign_and_return():
    constructs = _graph()
    assert any(c.target == "x" and c.value == "row + 1" for c in constructs if c.kind == ASSIGN)
    assert any(c.value == "x" for c in constructs if c.kind == RETURN)


def test_dispatch_python():
    constructs = _graph("if a == 1:\n    pass\n")
    assert any(c.kind == BRANCH for c in constructs)


if __name__ == "__main__":
    for fn in (test_branch_preserves_value_verbatim, test_call_captured_with_args,
               test_assign_and_return, test_dispatch_python):
        fn()
    print("OK test_code_graph")
