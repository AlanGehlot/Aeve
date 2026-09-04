# Aeve — the misses fixed, and how (2026-09-03)

Follows `aeve-PIPELINE.md` and `aeve-what-it-misses.md`. Same 20 planted bugs
(L2D), same scout and bridge answers (those stages are unchanged and their
replies were reused), fresh tree pass and pass 2 with the repository hidden,
every answer checked against the files its own prompt printed.

**Nothing below is fitted to L2D.** Every change reads its facts off whatever
corpus is loaded — token positions, literal values, sibling entries, the
filesystem — and none names a language, a project, or a token. L2D is the
test corpus; the smoke test at the end runs the same code on a different one.

## Result

```
                                   before (bi)        now
target FILE rank in the pool
  median                              6.5              3.5
  top-10                            14/20            15/20
  top-20                            14/20            18/20
  sum of ranks (capped 400)          340              181
tree pass shortlisted it            19/20            20/20
FILE (Hit@1)                        17/20  85%       20/20  100%
LINE (+-1)                          17/20  85%       20/20  100%
confirmed, right on file            15/16            16/16
out-of-prompt answers                   1                0
determinism (same config twice)   unverified     byte-identical pools
```

Per-case pool rank, before -> after (bug numbers as in the injector):

```
 1: 5->1    2: 9->11    3: 9->2    4: 28->13   5: 2->1    6: 1->5   7: 4->1
 8: 4->4    9: 25->11  10: 67->6  11: 6->2    12: 7->3   13: 26->6  14: 7->6
15: 1->2   16: 1->1    17: 87->58 18: 2->1    19: 1->1   20: 48->46
```

All three former end-to-end losses (16, 17, 20) are now right on file and
line. n is still 20; one case is five points.

## What was actually wrong, in order of damage

### 1. `oddity` was 95% noise, and most of it was string literals

The ledger for bug 17 (`int str_len = 1;`) showed rank 1 held by
`parser/tokenizer.py::Tokenizer` with 696 scored lines summing to 1,185 — and
the lines were `"NOT": "NOT",`, `"AWAIT": "AWAIT",`. A string whose content
is key-shaped yields its content as a word piece (correct: `"role"` should
match `role`), so `"NOT"` put the token `not` into the stream between `#str`
and `:`, a slot the corpus never writes `not` in. `oddity` scored each as a
p=0.00 missing-token anomaly and a keyword table became the most anomalous
code in the repository.

Dropping the piece instead cost matches (`'return'` in a grammar table IS
what a report about returning is about; three cases lost 10–40 ranks). So
the piece stays for matching and carries a tag:

- `SPiece(str)` — a word piece from a string literal. Equal to the plain
  string for every purpose that lands, matches, hashes or pickles; excluded
  from every syntax statistic (never a context neighbour, never tested as a
  keyword or operator).
- `NumTok(str)` — `#num`, remembering the literal in `.val`. Feeds a new
  `numctx` table: which values the corpus writes between the same two
  neighbours (`= 0 ;` 55 times, `= 1 ;` 7). A rare value in a slot with a
  dominant habit (usual ≥ 50%) is a surprise. This is what finally makes
  `int str_len = 1;`, `depth + 0` and `i <= 3` visible without vocabulary.
- `CapKw(str)` — a keyword-spelled name written with a capital (`Exec(`,
  `Type`): no keyword ever is, so it is never tested as one.
- `kw_ident` — keywords this corpus demonstrably uses as identifiers
  (`type`, `match`, `print`… in Python's highlights.scm; `node.type`,
  `int type;` in the code). A token seen ≥3 times after `.` or before
  `, ; = )` is a name here. Read off the corpus, no list.
- The "inserted keyword" direction asked a backed-off question — "how often
  does `as` follow `)`" — to which the answer for every keyword is "rarely";
  421 of 8,905 lines were surprises and none were bugs. It now fires only
  where the corpus has a habit for that exact slot (both neighbours known).
- `;` is punctuation (it was not tokenised at all), and the last token of a
  line has a context (`$` as the right neighbour). `x = 1` at the end of a
  line was outside every table.
- The last-token blind spot and the tables are built in one post-pass over
  `lines`, after the tokens are in.

```
oddity fires on             before            after
  lines of the corpus       1,037 (11.6%)     222 (2.5%)
  planted target lines      4                 3
     of which a real signal 1 (bug 10, `<=`)  3 (bug 7 `+ 0`, bug 10 `<=`, bug 17 `= 1`)
     of which an accident   3 (`match`, `not`, `'return'` read as keywords)
```

`Web.oddity_parts` returns the individual surprises; `Web.reduce_odd` picks
sum/max/mean/rate. `rig.oddity` now calls those instead of carrying a copy
of the arithmetic that drifted.

### 2. A function's score was a count of its lines

`_collapse` sums line scores, so a 169-line generator function beat a
two-line struct body on volume. The score is now divided by
`sqrt(lines that scored)` in `web_locator` itself (`AEVE_WEB_FUNC_P`, default
0.5) — the engine, not the harness. Only lines with a non-zero score count:
`min_hit=1` admits a line on a floor token at 0.00, and dividing a 56-line
table by sqrt(56) for two real lines sank it from 66 to 146.

Measured against the oddity fix alone: median 4.5 → 3.5, top-20 16 → 18.
Also tried and rejected on the same run: reciprocal-rank fusion of sum and
peak (median 10), max (6.0), top-3 sum (3.0 but worse tail), oddity as a
multiplier (no change).

Two harness defects found on the way: `collapse != "sum"` in `rig.run`
rebuilt the candidates AFTER the multipliers, silently discarding `name_w`,
`prose_w` and `ctx_w` — every non-sum collapse was ever measured without
them. And `odd_mode="product"` was ignored unless `force_rescore` was also
set. Both fixed.

### 3. The map showed keys; the bug was in a value — and in a struct field

`meta.py` kept only the key of each entry row. It now prints `key=value` for
values up to 44 characters, chosen in three tiers: entries on lines the
search actually landed on (`hot`, new in the extract), entries whose value
differs from what sibling tables mostly hold under the same key, then an
even spread. Bug 20's map line became
`python_grammar #46 {return_bare='return', return_stmt='return', …}` and the
tree pass put it first.

`tsgraph.decisions` did not treat a class body as a scope, so a C++ struct's
field initialisers had no rows and `Context` rendered as a bare name. The
class body is now a scope (as `func_map` already said), and a declaration
carrying a `default_value` / `value` / `default` field at class or module
level is an entry row — `Context #72 {str_len=1, pos=0, …}`. That is what
got bug 17 shortlisted (#2) and then named.

### 4. Pass 2 had no cross-file evidence — `evidence.py` (new)

Computed once per corpus, O(codebase), shown only under shortlisted lines as
`# fact:` notes, phrased as checkable statements:

- **entries** — every `LHS: RHS` / `LHS = RHS` segment (split at top-level
  commas, so a dict literal yields one per entry), grouped by LHS across the
  corpus, one vote per (key, scope). For a shown line: what the other
  occurrences of the same key hold. Same-scope uses are excluded (a loop
  assigning `i` three times is one habit), and only value-shaped RHS count
  (a literal in it; `json.load(f)` is what code does with data, not data).
- **paths** — a string literal that names a directory under the root:
  what is actually in it (`'codegen/grammar' is an existing directory with
  26 entries: .grammar x25, .grammer x1`), or a path-looking literal that
  does not exist. Asked of the filesystem, so data files count.
- **habits** — the `oddity` surprises as sentences (`` `1` between `=` and
  `;`: this repo writes `0` there 91% of the time ``).

Bug 16 (`.json` for `.grammar`) went from "named the sibling script" to
right-on-line with the directory fact under the `os.listdir` line. 316
facts across the 20 pass-2 blocks, capped at 6 per candidate.

### 5. Small things

- `assemble.norm_key`: `./file.py::fn` and `file.py::fn` are one candidate;
  the map prints the root as `./` and a model that copies it is right.
- Determinism verified: two runs of one configuration produce
  byte-identical 400-pools on all 20 cases.
- The `dead` word channel: the spy is fine. The cases with no dead words
  are cases where every word lands on something, at the floor if nothing
  else. Not a bug, but "dead" measures "landed nothing at all", which is a
  weaker statement than it sounds.

## What is still true

- **Bug 17 was answered against a second, real bug.** The old "unsound
  confirm" (`parser/tokenizer.py:904`, `while i <= length: ch = content[i]`)
  is a genuine off-by-one in L2D that nobody planted, and the model's
  reasoning about it is correct on the shown source. It is now beaten, not
  refuted. Expect this whenever a corpus has more than one true bug.
- Decoy words ("parser" in a report about a C++ string) are not addressed
  and probably cannot be lexically. The struct now reaches the shortlist
  through its map row, not through retrieval rank (72).
- Cases are still batched into one prompt per stage (§7.3 of PIPELINE.md).
- The scout and the bridge were not re-run. Their stages did not change.
- n = 20, one run each of the tree pass and pass 2.

## Smoke test on a different corpus

The same code over the engine's own `thinking/` folder (36 files): builds,
`kw_ident` derives `{type}`, oddity fires on 3.7% of lines, candidate
retrieval and `evidence.annotate` run end to end. It proves nothing about
accuracy; it proves nothing here is keyed to L2D.

## Files

Engine (`D:\Aeve`): `c2e_web.py`, `thinking\rig.py`, `thinking\cpg.py`,
`thinking\tsgraph.py`, `thinking\web_locator.py`, `thinking\hybrid.py`,
`thinking\expand.py` (was only in the container), `thinking\evidence.py` (new).
Harness (`D:\Aeve\l2d_harness`): `stage_b.py`, `meta.py`, `assemble.py`
(engine found by layout or `AEVE_ENGINE`), `score_l2d.py` (the scorer —
reads `key.json`; nothing else does), `diag.py`, `ledger.py`,
`run_stage.sh`, `hide_all.sh`, and `replies/` + `prompts/` for this run
(`*_f2_*`). `engine_changed/` on disk is now stale; the live files are the
ones above.
