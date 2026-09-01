"""
First-ever tests for the LIVE edit layer (aeve_anchor.line_journal — what the
aeve_edit tool actually calls). Pins the H-7/E-1 drift fixes and the fswrite
write-safety guarantees (E-M1/E-M2/E-M4).
"""
import os
import stat
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aeve_anchor.line_journal import (BATCH, LineJournal, apply_batched_edit)


def _numbered_file(tmp_path, n=120, crlf=False):
    eol = "\r\n" if crlf else "\n"
    path = os.path.join(tmp_path, "f.py")
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(eol.join(f"line_{i:04d}()" for i in range(1, n + 1)) + eol)
    return path


# --------------------------------------------------------------------------- #
# H-7: the inner-growth double count
# --------------------------------------------------------------------------- #

def test_grown_batch_window_does_not_leak_into_next_batch(tmp_path):
    """After an edit adds k lines inside batch 1, re-slicing batch 1 must
    cover exactly k extra lines — the old code covered 2k, silently exposing
    the first k lines of batch 2 to the next SEARCH."""
    j = LineJournal()
    key = "f"
    # an edit at stable line 10 grew the file by 5 lines
    j.record_edit(key, 10, 1, 6)
    start, end = j.batch_to_current_slice(key, [1])
    assert start == 0
    assert end == BATCH + 5          # was BATCH + 10 with the double count

    # batch 2 shifts down by exactly the growth
    start2, end2 = j.batch_to_current_slice(key, [2])
    assert start2 == BATCH + 5
    assert end2 == 2 * BATCH + 5


def test_search_confined_to_grown_batch_refuses_leaked_region(tmp_path):
    """End-to-end version: grow batch 1, then try to match a line that lives
    at the TOP of batch 2. With the leak, the batch-1 window contained it."""
    path = _numbered_file(tmp_path, n=120)
    j = LineJournal()
    # grow batch 1 by 5 lines
    status, reason = apply_batched_edit(
        path, [1], "line_0010()", "line_0010()\n" + "\n".join(f"new_{i}()" for i in range(5)),
        journal=j, file_key=path)
    assert status == "applied", reason
    # line_0051 is the first line of stable batch 2 — an edit scoped to batch 1
    # must NOT find it
    status, reason = apply_batched_edit(
        path, [1], "line_0051()", "changed()", journal=j, file_key=path)
    assert status == "failed"
    assert "not found" in reason.lower()
    # …and scoped to batch 2, it must succeed at the right place
    status, reason = apply_batched_edit(
        path, [2], "line_0051()", "changed_51()", journal=j, file_key=path)
    assert status == "applied", reason
    content = open(path, encoding="utf-8").read()
    assert "changed_51()" in content
    assert content.count("line_0051()") == 0


def test_three_sequential_growth_edits_keep_labels_valid(tmp_path):
    """The E-1 class: the leak compounded per growth edit."""
    path = _numbered_file(tmp_path, n=200)
    j = LineJournal()
    for target, grow in (("line_0005()", 3), ("line_0020()", 4), ("line_0040()", 2)):
        status, reason = apply_batched_edit(
            path, [1], target,
            target[:-2] + "_v2()\n" + "\n".join(f"pad_{target}_{i}" for i in range(grow)),
            journal=j, file_key=path)
        assert status == "applied", (target, reason)
    # stale batch-3 label must still resolve to stable lines 101..150
    status, reason = apply_batched_edit(
        path, [3], "line_0101()", "batch3_edit()", journal=j, file_key=path)
    assert status == "applied", reason
    assert "batch3_edit()" in open(path, encoding="utf-8").read()


# --------------------------------------------------------------------------- #
# E-1: drift recorded at the real edit line
# --------------------------------------------------------------------------- #

def test_drift_recorded_at_edit_line_not_batch_start(tmp_path):
    path = _numbered_file(tmp_path, n=100)
    j = LineJournal()
    # edit at stable line 30 (inside batch 1), grows by 4
    status, reason = apply_batched_edit(
        path, [1], "line_0030()",
        "line_0030()\na()\nb()\nc()\nd()", journal=j, file_key=path)
    assert status == "applied", reason
    edits = j._edits[path]
    assert len(edits) == 1
    pos, delta = edits[0]
    assert delta == 4
    assert pos == 30            # the old code recorded 1 (the batch start)
    # a line ABOVE the edit but in the same batch is therefore un-drifted
    assert j.stable_to_current(path, 15) == 15
    # and a line below it is shifted
    assert j.stable_to_current(path, 60) == 64


def test_current_to_stable_roundtrip():
    j = LineJournal()
    key = "k"
    j.record_edit(key, 10, 1, 4)     # +3 at 10
    j.record_edit(key, 40, 5, 2)     # -3 at 40
    for stable in (1, 9, 10, 11, 25, 39, 55, 90):
        current = j.stable_to_current(key, stable)
        assert j.current_to_stable(key, current) == stable


# --------------------------------------------------------------------------- #
# matching behaviour
# --------------------------------------------------------------------------- #

def test_ambiguous_match_refused(tmp_path):
    path = os.path.join(tmp_path, "a.py")
    body = "def f():\n    x = 1\n\n\ndef g():\n    x = 1\n"
    open(path, "w", newline="").write(body)
    status, reason = apply_batched_edit(path, [1], "    x = 1", "    x = 2")
    assert status == "failed"
    assert "2 locations" in reason
    assert open(path).read() == body          # untouched


def test_whitespace_flexible_match(tmp_path):
    path = os.path.join(tmp_path, "a.py")
    open(path, "w", newline="").write("class A:\n    def m(self):\n        return 1\n")
    # model dropped the indentation entirely — aider's chain recovers it
    status, reason = apply_batched_edit(
        path, [1], "def m(self):\n    return 1", "def m(self):\n    return 2")
    assert status == "applied", reason
    assert "        return 2" in open(path).read()


def test_crlf_preserved(tmp_path):
    path = _numbered_file(tmp_path, n=10, crlf=True)
    status, reason = apply_batched_edit(path, [1], "line_0003()", "changed()")
    assert status == "applied", reason
    raw = open(path, "rb").read()
    assert b"changed()\r\n" in raw
    assert b"\r\n" in raw and raw.count(b"\n") == raw.count(b"\r\n")


# --------------------------------------------------------------------------- #
# fswrite guarantees (E-M1 / E-M2)
# --------------------------------------------------------------------------- #

@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_edit_preserves_executable_bit(tmp_path):
    path = _numbered_file(tmp_path, n=10)
    os.chmod(path, 0o755)
    status, reason = apply_batched_edit(path, [1], "line_0002()", "changed()")
    assert status == "applied", reason
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o755   # was reset to 0600


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_edit_through_symlink_edits_target(tmp_path):
    real = _numbered_file(tmp_path, n=10)
    link = os.path.join(tmp_path, "link.py")
    os.symlink(real, link)
    status, reason = apply_batched_edit(link, [1], "line_0002()", "via_link()")
    assert status == "applied", reason
    assert os.path.islink(link)                            # still a symlink
    assert "via_link()" in open(real).read()               # target changed
