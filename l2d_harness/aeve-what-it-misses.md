# Aeve — what the pipeline does NOT find

*Companion to `claude/aeve-PIPELINE.md`. Read that first for the architecture and
the numbers; this is the failure analysis: which kinds of bug it misses and why.*

Analysis is over the 20 bugs injected into L2D by string replacement, scored on
stage `bi` (the best complete chain: new scout + llm bridge + identifier-only
expansion), with the repository hidden for every model call.

---

## The 20 bugs, by what was changed

The 20 injected bugs, grouped by what was changed, with the target file's rank in
the local pool and whether the chain got it end to end (stage `bi`):

```
bug kind                         n  solved  pool ranks
constant swap (== 32 -> == 9)    3   3/3    [10, 2, 1]
string literal in a data table   3   2/3    [25, 7, 49]
type declaration (float -> int)  2   2/2    [3, 1]
value in a data table            1   1/1    [9]
arg dropped from a call          1   1/1    [5]
type check swapped               1   1/1    [2]
arithmetic (depth+1 -> depth+0)  1   1/1    [4]
enum swap (ADD -> SUB)           1   1/1    [28]
boundary (i<3 -> i<=3)           1   1/1    [81]
regex alternation dropped        1   1/1    [7]
index swap (group(0) -> group(1))1   1/1    [4]
negation flip (not in -> in)     1   1/1    [11]
missing quoting (repr(v) -> v)   1   1/1    [9]
literal swap ('.grammar'->'.json')1  0/1    [2]
init value (str_len = 0 -> 1)    1   0/1    [66]
```

By language: Python targets median rank 7.0 (top-10 8/11); C++ targets median 4.0
(top-10 6/9). **C++ is not systematically worse at the median** — but it owns the
long tail (28, 66, 81 against Python's worst of 49).

### The three it got wrong, and why

**Bug 16 — a sibling-file discrimination failure, not a retrieval one.**
`fix_grammars.py`: `endswith('.grammar')` → `endswith('.json')`. Report: *"the
script refuses to process any of my grammar files, it acts like the directory is
totally empty."* The target sat at **rank 2** in the pool and pass 2 was shown its
source — and still answered `update_grammars.py`. The repo has four scripts
(`fix_`, `update_`, `patch_`, `generate_grammars.py`) that all walk a directory of
grammar files and differ only in a string literal. Nothing in the report
distinguishes them, and nothing in the map does either. **Retrieval cannot help
here; this needs the model to notice which extension the rest of the repo writes.**

**Bug 17 — an initialiser has nothing to land on, and the report contains a
decoy.** `ast_eval.cpp`: `int str_len = 0;` → `= 1;`. Report: *"the string length
parser is always off by one."* Rank **66**, and pass 2 answered
`parser/tokenizer.py:904` **with `confirmed: true`**. Two compounding causes:
1. The buggy line's tokens are `int`, `str_len`, `0`. An initialiser carries no
   distinguishing vocabulary — there is no verb, no call, no name unique to it.
2. The word "parser" in the report lands hard on the Python `parser/` package,
   which is larger and lexically richer than one C++ function. The report's own
   vocabulary points away from the answer.
The LLM bridge did return `str_len`, `length`, `len` for this case and it still
ranked 66 — so the bridge admitted the right name but the ranking did not reward
it enough. **This is the one case where `oddity` should have carried it** (`= 1`
where the repo writes `= 0`) and did not.

**Bug 20 — the map shows KEYS, and the bug is in a VALUE.**
`generate_grammars.py`: `'return_stmt': 'return {value}'` → `'return'`. Rank
**49**, and the tree pass never shortlisted the file. The entry rows added this
session print a binding's keys (`python_grammar #60 {type_map, struct_def, ...}`)
— which fixed bugs 2, 4 and 15, where the key or the table's identity was the
signal. Here the key `return_stmt` is untouched; only its value lost `{value}`.
**A map of keys is blind to a bug in a value by construction.**

### The general shape of what it misses

1. **Bugs in a VALUE inside a data table.** The tree map prints keys. Any edit to
   a template string, a mapping's right-hand side, or a default is invisible at
   the map stage. (Fix: sample values, not just keys, for short values.)
2. **Bugs with no distinguishing vocabulary** — initialisers, constants,
   boundaries, `+ 0`. There is nothing for a lexical search to land on, so they
   depend entirely on `oddity` (shape disagreement with the rest of the corpus).
   Ranks 66 and 81 are both this kind. `oddity` is the component to strengthen.
3. **Near-identical sibling files.** Four scripts of the same shape differing by
   one literal. Retrieval puts the right one at rank 2 and the model still picks
   its neighbour. This is a discrimination problem and needs cross-file evidence
   (what do the OTHER files write here?), which the pipeline does not compute.
4. **Reports whose vocabulary points at the wrong component.** "parser" in a
   report about C++ string handling drags in the Python parser package. The
   pipeline has no notion that a word might be a decoy.
5. **What it finds easily:** anything whose change touches a NAME or a CALL —
   dropped argument, swapped enum, negation flip, missing quoting, regex change,
   type-check swap. All of those solved, most in the top 10.

### Suspicion, unverified

The `dead` word channel (words that landed nothing, shown to the bridge) is
recorded for only **13 of 20** cases. Either the other 7 genuinely have every word
landing something, or the `land_english` spy in `stage_b.py` is missing calls.
Worth ten minutes before trusting `dead` as a signal.

---

