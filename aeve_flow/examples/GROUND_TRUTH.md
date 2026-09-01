# Ground truth for `binary_search_buggy.py`

**Source:** `keon/algorithms` → `algorithms/searching/binary_search.py`, MIT, commit `e46c1a5`.
Real code from git, not authored for this demo.

**Seeded bug (one line):**

```
line 38:   while low <= high:     ->     while low < high:
```

A classic off-by-one: the loop guard must be **inclusive**. With `<`, the search
terminates one step early and misses any element that is only reachable when the
interval has narrowed to a single slot (`low == high`).

**Concrete failure:**

```
binary_search([1, 2, 3, 4, 5], 5)   # buggy -> -1   correct -> 4
```

Interestingly the file's *own* shipped doctests (`search 3`, `search 6`) are too
shallow to catch it — both still pass with the bug. The exhaustive ground-truth
test in `test_ground_truth.py` does catch it.

**Ground-truth fix:** restore the operator `<` → `<=` on the loop condition at
line 38. This is a single-operator value fix — no new code, so the deterministic
safe-edit path should handle it with **zero** model involvement.

**What "the idea works" means for this file:**

1. The big model (played by Claude) writes an intent expecting the loop guard to
   be inclusive — decided from *knowledge of binary search*, not by copying the
   code (the code says `<`).
2. The overlap localizes the divergence to that exact node.
3. The safe-edit applies `<` → `<=`, re-parses (must still parse), and the
   exhaustive test flips from FAIL to PASS.
