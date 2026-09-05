"""The runtime oracle for binary_search_buggy.py — exhaustive enough to actually
catch the seeded off-by-one (the file's own doctests are not).

`check_binary_search(fn)` returns (ok, detail). The simulation calls this on the
buggy file (expect FAIL) and again on the safe-edited file (expect PASS)."""
from __future__ import annotations

import importlib.util
from typing import Callable, Tuple


def load_binary_search(path: str) -> Callable:
    spec = importlib.util.spec_from_file_location("bs_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.binary_search


def check_binary_search(fn: Callable) -> Tuple[bool, str]:
    """Search every element (each index reachable, incl. the single-slot case)
    plus absent values, over a few arrays. Iteration-capped so a bad edit that
    would infinite-loop fails fast instead of hanging."""
    arrays = [[1, 2, 3, 4, 5], [10], [2, 4, 6, 8], list(range(0, 40, 2))]
    for arr in arrays:
        for i, v in enumerate(arr):
            got = _capped(fn, arr, v)
            if got != i:
                return False, f"search {v} in {arr}: expected {i}, got {got}"
        for absent in (min(arr) - 1, max(arr) + 1):
            got = _capped(fn, arr, absent)
            if got != -1:
                return False, f"search absent {absent} in {arr}: expected -1, got {got}"
    return True, "all searches correct (every index + absent values)"


def _capped(fn, arr, v, max_iter: int = 10_000):
    import signal
    # portable iteration guard without threads/signals: wrap array access count
    calls = {"n": 0}

    class Counting(list):
        def __getitem__(self, k):
            calls["n"] += 1
            if calls["n"] > max_iter:
                raise RuntimeError("iteration cap exceeded (likely infinite loop)")
            return list.__getitem__(self, k)

    try:
        return fn(Counting(arr), v)
    except RuntimeError:
        return "HANG"
    except Exception as e:
        return f"EXC:{type(e).__name__}"


if __name__ == "__main__":
    import sys
    import os
    here = os.path.dirname(os.path.abspath(__file__))
    fn = load_binary_search(os.path.join(here, "binary_search_buggy.py"))
    ok, detail = check_binary_search(fn)
    print(("PASS" if ok else "FAIL"), "-", detail)
    sys.exit(0 if ok else 1)
