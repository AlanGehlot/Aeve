# Aeve — pass 2 rebuilt around files and a budget (2026-09-03, second round)

Follows `aeve-tightened-2026-09-03.md`. This round takes the seven-point
attribution from the packed `aeve_backup` run and fixes the joints it names,
in the harness and engine on `D:\Aeve`. Measured on L2D (the corpus reachable
from this session); `D:\aeve_backup` was not connected, so the numbers there
are still to be run — the code is the same.

Nothing here is fitted to a corpus: every mechanism reads the grammar, the
index, or the filesystem of whatever repository is loaded.

## Result on L2D (20 planted bugs, repository hidden for every model call)

```
                                  previous          file-first, 6k/case   3.5k/case
tree pass shortlisted the file     20/20               19/20               19/20
gold LINE printed in pass 2        n/a (units)         19/20 round 0       19/20
                                                        20/20 after round 1
FILE (Hit@1)                       20/20               19/20 -> 20/20 (r1)  19/20
LINE (+-1)                         20/20               19/20 -> 20/20 (r1)  19/20
confirmed, right                   16/16               20/20               19/19
pass-2 prompt, 20 cases            ~57k tok            134k (r0+r1)         76k
```

The one round-0 miss (bug 8, `flat.cpp`, a struct field typed `int` for
`float`) is exactly the attribution's #3: the tree pass missed the file (pool
rank 4). The reserve put it in the file order, round 0 spent its budget before
reaching it, and the confirmed-driven round 1 printed it, at which point the
model confirmed with the sibling fact (`end_test.cpp:8` declares `float
weight;`). That is the mechanism working, not luck.

## What changed, by the attribution's numbering

**#1 Selection and display keyed to the same unit — file-first pass 2.**
`assemble.p2_prompt` no longer prints the units the tree named. The tree
reply decides the FILE ORDER (files weighted by shortlist position); a token
budget per case (`P2_BUDGET_TOK`, default 4000) is shared 4:2:2:1:1 across
files and each file is filled best region first:

```
tier 0  the units the shortlist named, whole
tier 1  the structural window around every hot line of the file, best
        score first (see "smart radius" below)
tier 2  the file's other candidates in pool order
tier 3  everything else, top to bottom
```
`...` marks gaps; line numbers are the file's own; a file that fits is
printed whole. A unit-level guess can no longer hide the rest of its file.

**#3 The tree pass as reorder, not gate.** The file order is: the
shortlist's first file, then the top two files of the LOCAL order the
shortlist did not name (the reserve), then the rest of the shortlist's files,
then the pool by best rank. Scoring the two orders against each other
(1/rank x shortlist weight) was tried and was worse — the pool's rank-1 file
is exactly what the shortlist exists to overrule — so the reserve is a fixed
slot, not a weight. With the budget as the only remaining cut, a file at pool
rank 44 is reachable by raising one number.

**#2 Facts rise to the map.** `evidence.annotate(..., strong_only=True)`
yields the surprises only — a value against a dominant sibling habit
(usual ≥ 75%), an operator swapped within its own family (`<=` for `<`),
a directory literal with its real contents, a path that does not exist.
`stage_b` records up to three per file (`file_facts`), `assemble.tree_prompt`
prints at most `TREE_FACTS` (8) per case under the file headers as
`! line N: ...`, and `cpg.tree` renders them. The numeric-value channel is
deliberately NOT promoted to the map: a bigram slot is too coarse for a
file-level claim (`return 2` is "rare" because most returns are `return 0`),
and it stays under the line in pass 2. Cost: tree prompt 64k → 82k tokens for
20 cases.

**#4 More than one bug per file.** The answer is now
`{"bugs": [{file, line, confirmed, why, fix}, ...]}`, best first. The
scorer's FILE/LINE use `bugs[0]` only (strict); it reports separately when
the gold line appears later in the list. On L2D the model listed 2–7
defects per case and, for the three-bugs-in-one-file clusters (brainfuck,
ast_eval, generate_grammars), named all three in each answer.

**#5 `confirmed` drives escalation.** Round 1 runs only for unconfirmed
cases, repeats the previous answer, and spends a fresh budget in this order:
the rest of the file the model chose, then the files it has NOT seen in local
order, then the remainder of seen files. A round-1 answer replaces round 0
only if confirmed. Round 1 for the one unconfirmed case cost 7k tokens.

**#6 Token budget.** `P2_BUDGET_TOK` per case, `TREE_FACTS` per case, and
the scorer prints the pass-2 prompt's token count. 3.5k/case scored the same
as 6k/case at round 0 (19/20) for 44% fewer tokens.

**#7 Python-only units.** Not applicable to this harness: `hybrid.func_source`
and `evidence`'s scopes come from `polyglot_func_map` (tree-sitter, any
grammar) — the Rust files partition like the Python ones. If `packing.units`
lives in the aeve_backup harness, `tsgraph.func_map(path)` is the drop-in.

## The "smart radius" — `tsgraph.window(path, line)`

The structural neighbourhood of one line from the grammar, replacing a blind
`±N` slice: the statement the line belongs to (whole, capped at 12 lines with
the target's vicinity kept), one statement before and after (capped at 6),
and the head line of every enclosing multi-line construct — `def`, `class`,
`for`, `with`, the dict the entry sits in. No node kind is named: a statement
is a child of a node with several children; a construct is anything that
spans more than one line.

```
   20 for fn in os.listdir('codegen/grammar'):
   21     if not fn.endswith('.json'): continue
   22     path = os.path.join('codegen/grammar', fn)
```

And the grep half: `evidence.uses_facts` — for an identifier used in ≤ 8
lines of the corpus, every other site as `file:line`, from the index the web
already holds (`web.post`). Printed under the line with the other facts:
`` `str_len` also at ast_eval.cpp:38, ast_eval.cpp:45, ast_eval.cpp:61 (+1) ``.

## Also fixed

- `hybrid.func_source` capped spans at 40 lines; a `<module>` scope was cut
  before its tables. Cap is 400; the budget decides what is printed.
- `tsgraph.window` line counting (`text.count("\n") + 1` over-counted by one
  on files ending in a newline; `len(text.splitlines())`).
- `web._root` is recorded at build so `evidence` never has to guess the
  corpus root from `commonpath`.
- `hot` in the extract now carries the score, so a prompt builder can order
  hot lines across a whole file rather than per candidate.

## Open

- **The tree pass lost one file (7) with facts in the map** that it had
  shortlisted without them (v2). n=1; the map got 25% longer. The reserve
  and round 1 exist for exactly this, and they recovered it, but the map's
  own selectivity should be re-measured on aeve_backup where the tree pass
  missed 5 of 20.
- **`aeve_backup` not measured.** Connect the folder and point me at the
  packed harness; the same commands run there.
- Cases are still batched 20 per prompt.
