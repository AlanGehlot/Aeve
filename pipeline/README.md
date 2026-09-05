# Aeve_web — current state

The Phase-1 engine and the run pipeline. What each stage does is in
**ARCHITECTURE_phases.md**, preserved beside this file — its Phase 1 sections
are still accurate. **Its Phase 2 is not: `rank/` is dead.** No pipeline file
imports `symbolic`, `align`, `evaluate` or `autotune`; that job now lives in
`candidate_functions` + `_collapse` + the LLM stages.

Usage, every environment variable and the traps live in `../PIPELINE.md`.

---

## Where things are

```
engine + pipeline        Aeve_web\   (this folder)
the Rust index           c2e_index\  build, store and score the token web
the tokeniser            c2e_web.py, code2english.py  (repo root)
the agent                thinking\   (a separate product; do not confuse them)
benchmark fixtures       l2d_harness\
```

The engine moved out of `thinking\` into here this session. `thinking\` keeps
byte-identical copies of some files — **they are duplicates and will drift.**
`Aeve_web/web_locator.py` is still a shim rebinding to `thinking/web_locator.py`
through `sys.modules`, so those two cannot diverge; the rest can.

---

## What is Rust now, and what is not

| | language | verified |
|---|---|---|
| index storage + build | **Rust** | every structure identical to Python |
| `compose` + `oddity` (scoring) | **Rust** | identical rows, worst delta 8.9e-16 |
| tokenising (`line_tokens`, `declared_in`) | Python | tree-sitter, 366 languages |
| expansion, the swap seam, scout, assemble, rig | Python | — |

Rust does **not** replace `Aeve_web\`. It sits beside it: `emit.py` streams
tokens into the builder, `webindex.py` reads the built index back out.

```
                Python      Rust
index build      43 s       1.9 s     23x
peak memory   2,621 MB      32 MB     82x
index open       43 s      0.1 ms     mmap
compose         0.22 s     0.046 s    4.8x
```

**A number to correct, because it was mine and it was wrong.** I claimed the
scorer was ~20 s and would become ~0.2 s. `compose` alone is 0.22 s; the 20 s
was everything else in `candidate_functions`. The scorer speedup is 4.8x. The
real win was always the index build, not the loop.

Both stages are multithreaded and size themselves from the machine:
`emit.py` uses `min(cpus, 75% of free RAM / 256 MB)` processes; the scorer uses
`min(cpus, lines/20k)` threads. Output is byte-identical at any thread count.

---

## Bugs found in the Python this session

**`rel[:-3]` hardcoded `.py`.** Every path-derived scope word was truncated on
any other extension:

```
input_handler.h   -> input_handle    (loses the "r")
Button.svelte     -> Button.sve
WearableImpl.java -> WearableImpl.j
tools.cpp         -> tools.
```

It feeds `pscope`, `scope_files` and `fscope` — the channel answering "which
files does this name own" — so that channel was built from mangled words on
every non-Python corpus. `.h` is half of Chromium, `.java` all of GmsCore, and
`.svelte` is pagefind, **where all four misses were `.svelte` files.** Now
`os.path.splitext`. `SCHEMA` 13 -> 14 so no stale cache hides it.

**`filesel` did not know suffix test conventions.** Only `test_` prefixes and
`tests/` directories. Chromium's `*_unittest.cc` sailed through and took 12 of
the top 15 candidates on a scroll report. Fixed for C++, Go, Java, JS, Ruby:
4,645 -> 10,034 files correctly dropped.

**Data grammars produced fake candidates.** JSON/YAML/TOML/textproto are
tree-sitter languages, so each file became one `<module>` pseudo-function
scored by file length — 24 cursor-icon `.json` files outranked all real code.
The test is now asked of the grammar: a language with no function and no class
kinds describes data.

**`rig` died on a fixture with `line: null`.** File-level ground truth is
legitimate; `int(None)` made such a fixture unloadable.

**`find_queries_dir` was layout-dependent.** It searched only the engine's
directory and its parent for a folder named `*treesitter*`. Move the grammars
one level and it returns `None` — which does not raise. `load` returns a
language with no keywords and every token reads as a bare identifier. Now
honours `C2E_QUERIES` and searches `vendor/ third_party/ deps/ external/`.

### Two left deliberately unfixed

**The context wildcard collides.** Back-off keys are `(l, "*")` and `("*", r)`
with `"*"` spelled as an ordinary string, so in any corpus containing the
multiplication operator `swapctx[("+", "*")]` means BOTH "after `+`, anything"
and "after `+`, then `*`", summed into one bucket. The Rust builder reproduces
this exactly so a divergence cannot be mistaken for a fix. `--fix-wildcard`
separates them.

**`whole` is order-dependent.** `split_ident` drops pieces that are keywords,
and `Web.build` splits while the corpus union is still growing — so a file
processed before the language that makes `default` a keyword keeps that piece,
and one processed after loses it. **The same corpus indexed in a different file
order produces a different `whole` table.** The Rust emitter unions first and
is deterministic, which is why it differs from Python by exactly 4 keys:
`default`, `enum`, `public`, `using`.

---

## Bugs found in the Rust, all caught only by comparing

- **Posting cap.** The first "identical" verdict came from a 300-token random
  sample that missed the head of the distribution: `(` had 40,000 postings in
  Python and 62,223 in Rust. Python truncates at 40,000. Verify against the
  FULL vocabulary, never a sample.
- **Unsorted string tables** under a binary search. Right key count, right
  entries, every lookup empty.
- **The corpus union was never folded** in the emitter — `_rules_for` returns
  rules, `Web.build` is what unions them. `,` `is` `|` `null` `&&` were not
  marked swappable and **1,607 context keys silently vanished.**
- **The union again, in the parent** after the parallel rewrite: workers ran it,
  the parent wrote the `W` records without it.
- **`seen_split` per corpus instead of per file**, losing 84 `whole` entries.
- **The family fallback.** `fam = [...] or [t]` — when the exact pair offers no
  swappable alternative the family is the token itself, not everything.
  Passing `None` inflated the total and invented surprise: `odd` 21.09 against
  Python's 13.48 on one line.
- **`f32` weights**, agreeing only to five decimals — enough to reorder
  adjacent candidates.

---

## Open

- **Chromium hybrid run** — not done. The index no longer OOMs, so it should
  take ~1-2 min. But the report ("scroll events while unfocused") says *"Fix:
  does not yet exist"*, so there is **no gold file** — it is a demonstration,
  not a benchmark.
- **pagefind rerun has no key.** `/home/claude/pf/cases50.json` is the wrong
  fixture for that corpus (its `qname`s appear 0/20 times in pagefind's
  vocabulary). Needs the real key, or a fresh injection blind to whoever runs
  the pipeline. Both the old accuracy (13/20 exact) and the old cost are
  pre-batching and must be re-measured **together, from one run**.
- **git signals unmeasured.** `gitsig.py` implements recency, churn and
  commit-message vocabulary; none is validated. A benchmark of 21 real flang
  bugs with fix commits was built for exactly this and never run. Always run
  `churn` beside `recency` — they agree on nearly every actively-developed
  file, so a gain from recency means nothing without the control.
- **Step 3 not started**: tokenising in Rust, ~142 arborium grammar crates,
  the last ~9 s of index build. It is also the only step that touches the
  zero-dependency policy.
- **Duplicates**: `thinking\` still holds engine copies; `l2d_harness\` still
  holds pipeline copies. Byte-identical today, drifting tomorrow.

---

## Rules that keep a measurement honest

- Never read where a bug was injected. Predict.
- Turn git signals OFF for synthetic benchmarks — the injected bug is the only
  recent change, so recency scores 20/20 and measures nothing.
- Verify against the full vocabulary, not a sample.
- Pair cost and accuracy from ONE run.
- Bump `SCHEMA` whenever index construction changes, or a stale cache hides it.
