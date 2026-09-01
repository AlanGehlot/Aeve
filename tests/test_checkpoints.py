"""
Checkpoints: the undo story (gap #1). Shadow-git store + copy fallback.
"""
import os
import shutil
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import checkpoints as cp

needs_git = pytest.mark.skipif(shutil.which("git") is None,
                               reason="git not installed")


def _ws(tmp_path):
    ws = os.path.join(tmp_path, "proj")
    os.makedirs(ws)
    with open(os.path.join(ws, "a.py"), "w") as f:
        f.write("original_a\n")
    with open(os.path.join(ws, "b.py"), "w") as f:
        f.write("original_b\n")
    return ws


@needs_git
def test_snapshot_restore_roundtrip(tmp_path):
    ws = _ws(tmp_path)
    store = cp.GitShadowStore(ws)
    first = store.snapshot("task: initial")
    assert first and first["id"]

    # mutate + create
    open(os.path.join(ws, "a.py"), "w").write("EDITED\n")
    open(os.path.join(ws, "new.py"), "w").write("i am new\n")

    outcome = store.restore(first["id"])
    assert open(os.path.join(ws, "a.py")).read() == "original_a\n"
    assert not os.path.exists(os.path.join(ws, "new.py"))   # created-after: removed
    assert "new.py" in outcome["files_removed"]


@needs_git
def test_noop_snapshot_writes_nothing(tmp_path):
    ws = _ws(tmp_path)
    store = cp.GitShadowStore(ws)
    assert store.snapshot("one") is not None
    assert store.snapshot("two, unchanged") is None         # byte-identical
    assert len(store.list()) == 1


@needs_git
def test_restore_is_itself_undoable(tmp_path):
    ws = _ws(tmp_path)
    store = cp.GitShadowStore(ws)
    first = store.snapshot("task: start")
    open(os.path.join(ws, "a.py"), "w").write("WORK\n")
    outcome = store.restore(first["id"])                    # undo
    pre = outcome["undo_of_restore"]
    assert pre
    store.restore(pre)                                      # redo
    assert open(os.path.join(ws, "a.py")).read() == "WORK\n"


@needs_git
def test_shadow_repo_never_touches_user_git(tmp_path):
    ws = _ws(tmp_path)
    import subprocess
    subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
    head_before = os.path.join(ws, ".git")
    mtimes = {p: os.path.getmtime(os.path.join(head_before, p))
              for p in os.listdir(head_before)
              if os.path.isfile(os.path.join(head_before, p))}
    store = cp.GitShadowStore(ws)
    store.snapshot("task: x")
    open(os.path.join(ws, "a.py"), "w").write("changed\n")
    store.snapshot("edit")
    # the user's .git top-level files are byte-untouched
    for p, m in mtimes.items():
        assert os.path.getmtime(os.path.join(head_before, p)) == m


@needs_git
def test_ignored_junk_not_snapshotted(tmp_path):
    ws = _ws(tmp_path)
    os.makedirs(os.path.join(ws, "node_modules"))
    open(os.path.join(ws, "node_modules", "big.js"), "w").write("x" * 10)
    store = cp.GitShadowStore(ws)
    cp_info = store.snapshot("task: s")
    assert cp_info
    open(os.path.join(ws, "node_modules", "big.js"), "w").write("y" * 10)
    # junk churn alone is not a change
    assert store.snapshot("after junk churn") is None


@needs_git
def test_last_task_start_and_labels(tmp_path):
    ws = _ws(tmp_path)
    store = cp.GitShadowStore(ws)
    store.snapshot(cp.task_start_label("build the thing"))
    open(os.path.join(ws, "a.py"), "w").write("v2\n")
    store.snapshot("before aeve_edit")
    cp._MANAGERS[os.path.realpath(ws)] = store
    last = cp.last_task_start(ws)
    assert last is not None
    assert last["label"].startswith("task: ")


def test_copy_store_roundtrip(tmp_path):
    ws = _ws(tmp_path)
    store = cp.CopyStore(ws)
    a = os.path.join(ws, "a.py")
    n = os.path.join(ws, "brand_new.py")
    snap = store.snapshot("task: t", force_paths=[a, n])    # n doesn't exist yet
    assert snap
    open(a, "w").write("EDITED\n")
    open(n, "w").write("created later\n")
    outcome = store.restore(snap["id"])
    assert open(a).read() == "original_a\n"
    assert not os.path.exists(n)
    assert "brand_new.py" in outcome["files_removed"]
