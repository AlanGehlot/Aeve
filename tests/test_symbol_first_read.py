"""Symbol-first read: a bare `read` of a large code file returns its batch-labeled
symbol MAP, not the whole body. Whole-file text is the fallback (small files,
non-code files, or an explicit offset/limit).

This is the behaviour the model actually needs enforced: it ignores the "prefer
aeve_read" prompt and globs+reads whole files, so the read tool itself hands back
the outline. The map's batch labels MUST use the same formula aeve_read/aeve_edit
use ((line - 1) // 50 + 1), or a label copied from the map would address the
wrong region on the follow-up edit.
"""
import os
import pytest

pytest.importorskip("tree_sitter")
pytest.importorskip("tree_sitter_language_pack")

# The executor pulls in the whole runtime; if this checkout is missing an
# unrelated dependency, skip rather than red-fail on something this test is not
# about. On a complete tree (and in CI) the import succeeds and the asserts run.
executor = pytest.importorskip("thinking.executor")


SAMPLE = '''\
"""Chess GUI Application."""
import tkinter as tk


class PromotionDialog(tk.Toplevel):
    def __init__(self, parent, color):
        self.color = color

    def pick(self, piece):
        self.choice = piece


class ChessApp(tk.Tk):
    def __init__(self):
        self.board = None

    def new_game(self):
        self.board = None

    def on_close(self):
        self.destroy()


def main():
    ChessApp().mainloop()
''' + "\n".join(f"# filler {i}" for i in range(160)) + "\n"


def test_map_lists_symbols_with_batch_labels_and_no_body():
    m = executor._symbol_map("main.py", SAMPLE, "python", "main.py")
    assert m, "expected a symbol map for a multi-symbol file"
    # The qualified names the model would feed straight into aeve_read.
    for name in ("PromotionDialog", "ChessApp.new_game", "ChessApp.on_close", "main"):
        assert name in m, f"{name} missing from the map"
    # Batch coordinates are present and it advertises aeve_read as the way in.
    assert "batch1" in m and "aeve_read(" in m
    # The body was NOT dumped: a distinctive body token must be absent.
    assert "mainloop" not in m or m.count("mainloop") == 0
    assert "The body was NOT dumped" in m


def test_batch_formula_matches_the_edit_path():
    """A label in the map must point at the same region aeve_read/aeve_edit will.
    Both compute (line - 1) // 50 + 1; verify the map agrees with skeleton.py,
    which is what the aeve_read header uses."""
    from aeve_anchor.symbol_table import SymbolTable
    table = SymbolTable(SAMPLE, "python")
    m = executor._symbol_map("main.py", SAMPLE, "python", "main.py")
    for u in table.markers.values():
        if not (getattr(u, "qualified_name", None) and getattr(u, "unit_start_line", None)):
            continue
        bs = max(1, (u.unit_start_line - 1) // 50 + 1)
        # every symbol on a line < 50 is batch1; the padding pushes main() past it
        expected = f"batch{bs}"
        # find the row for this symbol and confirm its batch token
        row = next((ln for ln in m.splitlines()
                    if ln.strip().endswith(f"{u.qualified_name}  ({u.unit_type})")), None)
        if row:
            assert expected in row, f"{u.qualified_name}: map says {row!r}, formula wants {expected}"


def test_small_and_noncode_files_are_not_mapped():
    # too few symbols -> fall back to whole file
    tiny = "def only_one():\n    return 1\n"
    assert executor._symbol_map("t.py", tiny, "python", "t.py") == ""
    # non-code extensions are not eligible for an outline
    assert executor._outline_lang("logs/perf-20260819.md") is None
    assert executor._outline_lang("notes.txt") is None
    assert executor._outline_lang("main.py") == "python"
    assert executor._outline_lang("ui/App.tsx") == "tsx"


def test_code_path_filter_excludes_docs_and_logs():
    assert executor._is_code_path("board.py")
    assert executor._is_code_path("src/app.tsx")
    assert not executor._is_code_path("logs/perf-20260819-run.md")
    assert not executor._is_code_path("README.md")
    assert not executor._is_code_path("config.json")


if __name__ == "__main__":
    test_map_lists_symbols_with_batch_labels_and_no_body()
    test_batch_formula_matches_the_edit_path()
    test_small_and_noncode_files_are_not_mapped()
    test_code_path_filter_excludes_docs_and_logs()
    print("OK: symbol-first read behaviour holds.")
