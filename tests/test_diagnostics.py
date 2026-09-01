"""git_bisect and probe — exercised for real, not mocked.

probe runs a real subprocess and must leave the file byte-for-byte as it found
it. git_bisect builds a throwaway repo with a planted regression and must name
the exact bad commit and restore HEAD. Both are skipped only if their host tool
(python/git) or tree-sitter is unavailable.
"""
import os
import ast
import shutil
import asyncio
import subprocess
import tempfile
import pytest

pytest.importorskip("tree_sitter")
diag = pytest.importorskip("thinking.diagnostics")


def test_split_exprs_respects_brackets():
    assert diag._split_exprs("a, b.c, f(x, y)") == ["a", "b.c", "f(x, y)"]
    assert diag._split_exprs("board.state, self.turn") == ["board.state", "self.turn"]
    assert diag._split_exprs("") == []


def test_inject_keeps_file_valid_and_after_docstring():
    src = (
        "def compute(x):\n"
        '    """doc"""\n'
        "    y = x * 2\n"
        "    return y\n"
    )
    new, why = diag._inject_python_probe(src, "compute", ["x"])
    assert why is None and new is not None
    ast.parse(new)                                    # still valid Python
    assert "[AEVE-PROBE]" in new
    lines = new.splitlines()
    # docstring stays the first body line; the probe goes AFTER it, before `y =`
    assert lines[1].strip() == '"""doc"""'
    assert any("AEVE-PROBE" in l for l in lines[2:5])


def test_inject_reports_missing_symbol():
    new, why = diag._inject_python_probe("def a():\n    return 1\n", "nope", ["x"])
    assert new is None and "not found" in why


def test_probe_captures_value_and_reverts_file(tmp_path):
    f = tmp_path / "mod.py"
    original = (
        "def compute(x):\n"
        '    """double it"""\n'
        "    y = x * 2\n"
        "    return y\n"
        "\n"
        'if __name__ == "__main__":\n'
        "    compute(21)\n"
    )
    f.write_text(original, encoding="utf-8")
    out = asyncio.run(diag.probe(
        file=str(f), symbol="compute", expr="x",
        run_cmd=f'python "{f}"', workspace=str(tmp_path)))
    assert "x = 21" in out, out
    # the file must be exactly as it started — instrumentation fully reverted
    assert f.read_text(encoding="utf-8") == original


def test_probe_reverts_even_when_path_not_hit(tmp_path):
    f = tmp_path / "mod2.py"
    original = "def helper(a):\n    b = a + 1\n    return b\n"
    f.write_text(original, encoding="utf-8")
    out = asyncio.run(diag.probe(
        file=str(f), symbol="helper", expr="a",
        run_cmd='python -c "print(1)"', workspace=str(tmp_path)))
    assert "reverted" in out.lower() or "never called" in out.lower() or "not hit" in out.lower()
    assert f.read_text(encoding="utf-8") == original     # unchanged despite no capture


def _git(args, cwd):
    subprocess.run(["git", "-c", "user.email=t@t.dev", "-c", "user.name=t"] + args,
                   cwd=cwd, check=True, capture_output=True, text=True)


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_git_bisect_finds_the_regression(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(["init", "-q"], repo)
    calc = repo / "calc.py"

    calc.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    _git(["add", "."], repo)
    _git(["commit", "-qm", "good add"], repo)
    good = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo,
                          capture_output=True, text=True).stdout.strip()

    for i in range(2):                                # filler good commits
        (repo / f"f{i}.txt").write_text(str(i), encoding="utf-8")
        _git(["add", "."], repo); _git(["commit", "-qm", f"filler {i}"], repo)

    calc.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")  # THE BUG
    _git(["add", "."], repo); _git(["commit", "-qm", "refactor add"], repo)
    bad_commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo,
                                capture_output=True, text=True).stdout.strip()

    for i in range(2):                                # filler commits after the bug
        (repo / f"g{i}.txt").write_text(str(i), encoding="utf-8")
        _git(["add", "."], repo); _git(["commit", "-qm", f"later {i}"], repo)

    head_before = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo,
                                 capture_output=True, text=True).stdout.strip()

    test_cmd = 'python -c "import calc,sys; sys.exit(0 if calc.add(2,3)==5 else 1)"'
    out = asyncio.run(diag.git_bisect(
        good_ref=good, bad_ref="HEAD", test_cmd=test_cmd, workspace=str(repo)))

    assert bad_commit[:12] in out.replace("\n", " ") or bad_commit[:7] in out, out
    assert "first bad commit" in out.lower()
    # HEAD restored (not left detached mid-bisect)
    head_after = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo,
                                capture_output=True, text=True).stdout.strip()
    assert head_after == head_before, f"HEAD not restored: {head_after!r} != {head_before!r}"


def test_git_bisect_refuses_dirty_tree(tmp_path):
    if shutil.which("git") is None:
        pytest.skip("git not installed")
    repo = tmp_path / "d"
    repo.mkdir()
    _git(["init", "-q"], repo)
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    _git(["add", "."], repo); _git(["commit", "-qm", "init"], repo)
    (repo / "a.py").write_text("x = 2  # uncommitted\n", encoding="utf-8")   # dirty
    out = asyncio.run(diag.git_bisect(
        good_ref="HEAD", bad_ref="HEAD", test_cmd="python -c \"pass\"", workspace=str(repo)))
    assert "uncommitted" in out.lower() and out.startswith("Error")


if __name__ == "__main__":
    import types
    tmp = types.SimpleNamespace()
    print("run via pytest for tmp_path fixtures")
