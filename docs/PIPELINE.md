# Aeve — pipeline usage

How a bug report becomes a ranked list of functions, and how to run each stage.

> **The one rule to internalise first.**
> **Phase 1 decides PRESENCE. Phase 2 decides RANK.**
> If the answer is not in the pool Phase 1 hands over, no weight in Phase 2 can
> recover it. When a number looks wrong, check presence before touching a
> weight.

---

## 1. Layout

```
D:\Aeve\
  c2e_web.py            the indexer  (tokenise, project dictionary)
  code2english.py       the lexer
  vocab.py
  c2e_index\            THE RUST INDEX  -- build + read the token web
    Cargo.toml  src\format.rs  src\main.rs
    emit.py             Python tokenises and streams records
    webindex.py         mmap reader, no dependencies
  Aeve_web\             THE ENGINE + PIPELINE
    web_locator.py      candidate_functions: report -> candidate pool
    linker.py tsgraph.py filesel.py cpg.py hybrid.py evidence.py
    expand.py swap.py meaning.py prose.py conceptnet.py gitsig.py
    rig.py              the run harness
    scout.py            model reads the repo's NAMES before retrieval
    assemble.py         builds model prompts, scores replies
    stage_b.py meta.py drive.py
  thinking\             the coding agent (separate product)
  l2d_harness\          benchmark fixtures: inject, hide, score
```

`Aeve_web/web_locator.py` is currently a shim that rebinds to
`thinking/web_locator.py` through `sys.modules`, so both import paths are the
same module object and cannot drift.

---

## 2. Build the Rust index

```
cd D:\Aeve\c2e_index
cargo build --release
```

Zero dependencies by design — nothing to install, no C toolchain needed for
this crate.

### Index a repository

```
python emit.py <corpus-root> | target\release\c2e_index.exe build index.bin
python emit.py <corpus-root> | target\release\c2e_index.exe build index.bin --cap 0
target\release\c2e_index.exe stat index.bin
```

`emit.py` walks the corpus with `filesel`, tokenises each file with
`c2e_web.line_tokens` (tree-sitter, 366 languages) and streams records. It
holds ONE FILE at a time — peak 32 MB on a 751-file corpus, against 2,621 MB
for the Python builder.

`--cap N` bounds postings per token; the default 40,000 matches the Python
builder exactly. `--cap 0` lifts it. Lifting it CHANGES RANKING (on `cc/` it
takes `(` from 40,000 postings to 62,223), so only do it deliberately.

`--fix-wildcard` separates the context back-off key `"*"` from a literal
asterisk token. See §7.

### Read it

```python
import webindex
idx = webindex.open_index("index.bin")

idx.post["shuffle"]          # [(file_id, line_no), ...]   derived, not stored
idx.lindex["shuffle"]        # line ids
idx.lines[42]                # (file_id, line_no, (tok, tok, ...))
idx.vocab["shuffle"]         # term frequency
idx.df["shuffle"]            # document frequency
idx.tok_class["("]           # 'punct'
idx.tok_weight["#str"]       # 0.0
idx.swapctx[("=", ";")]      # {token: count}
idx.omitctx[("if", "*")]
idx.numctx[("=", ";")]
idx.pscope["handler"]        # {file_id, ...}
idx.scope_files["handler"]
idx.whole["handler"]         # {'input_handler', 'input_handler_proxy', ...}
idx.contains["MyClass"]      # {'method_a', 'method_b'}
idx.files[10]                # path
```

Nothing is materialised on open (0.1 ms); a posting list is a `memoryview`
onto the mapped file, so resident cost is the working set, not the corpus.

### Measured, `cc/` — 751 files, 24,186 tokens, 147,110 lines

| | Python | Rust |
|---|---|---|
| build | 43 s | 1.9 s |
| peak memory | 2,621 MB | 32 MB |
| open | 43 s | 0.1 ms |
| size | ~25 MB pickle | 12.3 MB |

Every structure verifies **byte-identical** to the Python index: `post`,
`lindex`, `lines`, `vocab`, `df`, token class/weight, `swapctx`, `omitctx`,
`numctx`, `pscope`, `scope_files`, `whole`, `contains`.

---

## 3. Locate — the one call that matters

```python
import web_locator as WL
funcs, words, n_files, timing = WL.candidate_functions(root, report_text)
```

Returns `{"rel/path.py::name": {...}}` — the candidate pool, capped at 900.

Key parameters:

| parameter | default | what it does |
|---|---|---|
| `max_funcs` | 900 | pool cap |
| `dirs` | `None` | directories the model chose |
| `dir_w` | `0` | >0 makes `dirs` a MULTIPLIER instead of a gate |
| `prefer` | `None` | files to boost; multiplies, never admits |
| `prefer_w` | 3.0 | how much |
| `prior_w` | `0` | corpus-derived directory prior |
| `file_mul` | `None` | any `{path: weight}` — the general channel |
| `scope_fallback` | env | see the trap in §7 |
| `extra_terms` | `None` | LLM-supplied terms, admitted BEFORE expansion |

**A gate is fatal, a bonus is not.** `dirs` excludes; everything else
multiplies. Presence cannot move by multiplying.

### Git as a ranking signal

```python
import gitsig
rec = gitsig.recency(root, weight=2.0)          # last-touch decay
chn = gitsig.churn(root, weight=2.0)            # CONTROL for recency
mv  = gitsig.MessageVocab(root)
voc = mv.multipliers(report_text, weight=2.0)   # commit messages as vocabulary

funcs, *_ = WL.candidate_functions(root, report, file_mul=rec)
```

All return `{}` when there is no history — deliberately. A synthetic benchmark
whose only recent commit is the injected bug would otherwise score itself.

**This is implemented but UNMEASURED.** Do not treat it as validated. A flang
benchmark of 21 real bugs with fix commits exists for exactly this comparison
and has not been run. Always run `churn` beside `recency`: they agree on almost
every actively-developed file, so a gain from recency means nothing until the
control says it is about time and not about churn.

---

## 4. Scout — a model reads the repo's NAMES before retrieval

Folder paths and file names only. Never a line of source.

```
python scout.py plan    ids.json                        # one_shot or drill_down
python scout.py folders ids.json step1_prompt.txt       # step 1: folders
python scout.py files   ids.json step1.json step2.txt   # step 2: files in them
python scout.py apply   ids.json reply.json [coarse]    # union both answers
```

Two independent answers, unioned. Measured on 20 planted bugs: one-shot 14/20,
step 2 alone 14/20, **union 20/20**. A model shown a listing declines to gate to
root about a third of the time whatever the prompt looks like, so the fix is two
chances rather than a better prompt.

**One tree per repository, one folder listing per run.** The tree does not
depend on the report; printing it per case cost 39,546 tokens where the tree is
1,977 of them.

---

## 5. The run harness

```
set AEVE_ENGINE=D:\Aeve\Aeve_web
set AEVE_REPO=D:\some\repo
python drive.py           # check out each case, run phase 1, cache the pool
python stage_b.py         # needs SWE_OUT and RIG_ROOT
python meta.py            # per-candidate class + mutation breadcrumbs
```

`AEVE_CASES` names a benchmark fixture. **It is read on first use, not at
import**, so a run driven by `(repo, report)` never needs it to exist. Absent a
fixture the pipeline still runs — that is the production path.

`AEVE_REPO` replaces the old `L2D_REPO`, which is still honoured.

---

## 6. Environment variables

### Engine

| var | default | meaning |
|---|---|---|
| `AEVE_ENGINE` | — | folder holding `rig.py`. Wins over auto-detection |
| `AEVE_REPO` | — | corpus root (`L2D_REPO` still works) |
| `AEVE_CASES` | `cases50.json` | benchmark fixture, read lazily |
| `AEVE_WEB_MAX_FUNCS` | 900 | candidate pool cap |
| `AEVE_WEB_SCOPE_FALLBACK` | 1 | **set to 0 for real repos** — see §7 |
| `AEVE_WEB_DIR_W` | 0 | >0 demotes `dirs` from gate to multiplier |
| `AEVE_WEB_PRIOR_W` | 0 | corpus-derived directory prior |
| `AEVE_WEB_PREFER_TOP` | 2 | how many preferred files count |
| `AEVE_WEB_NAME_W` | 2.0 | filename-match weight |
| `AEVE_WEB_FUNC_P` | 0.5 | function-level pooling |
| `AEVE_WEB_UNION_TOP` | 0 | union cap across channels |
| `AEVE_WEB_SHORTLIST_TIMEOUT` | 60 | seconds |
| `C2E_LANG` | — | force a language when queries are missing |
| `CN_PATH` | — | ConceptNet slice |

### Scout / harness

| var | default | meaning |
|---|---|---|
| `SCOUT_CAP` | 1400 | files named before folders collapse to counts |
| `SCOUT_ONE_SHOT_TOKENS` | 0 | 0 = never collapse to a single listing |
| `SWE_KEEP` | 400 | candidates kept |
| `RIG_ORDER_N` | 400 | **raise WITH `SWE_KEEP`** — capping here silently truncates |
| `SWE_DIFFUSE` | 0.10 | a word landing this share of files carries no location |
| `SWE_LLM` | — | set to 1 to use LLM terms; **this disables the spy** |
| `SWE_KEEP_DIRS` | — | set to keep `work/NNN/dirs.json` across runs |
| `BRIDGE_IDENTS` | 600 | identifiers shown to the vocabulary bridge |
| `P2_BUDGET_TOK` | 4000 | phase-2 prompt budget |
| `HYBRID_TOPN` | 10 | hybrid arm |

---

## 7. Traps

These are all real, each cost a measured run.

**`dirs: []` is not "no gate".** `scope_fallback` defaults to 1, so an empty
`dirs` falls through to `scope_of`, which takes the first word of the complaint
that matches a path. On 20 blind symptoms it chose `loop, base, index, keyword,
block, model, fix, check, provider, manager, home, init` — each gating the
search to one to seven files that could not hold the bug, and 13 of 20 targets
were gone before ranking ran. **Set `AEVE_WEB_SCOPE_FALLBACK=0` for any real
repository.**

**`SWE_KEEP=900` alone does nothing.** `RIG_ORDER_N` caps at 400
independently. Raise both.

**`SWE_LLM=1` disables the spy**, so `bridge.idents` comes back empty.

**Run `p1_nom` without `SWE_KEEP_DIRS` and it overwrites every
`work/NNN/dirs.json`**, voiding any experiment that depended on them.

**The context wildcard collides.** Back-off keys are `(l, "*")` and
`("*", r)` with `"*"` spelled as an ordinary string, so in any corpus with a
multiplication operator `swapctx[("+", "*")]` means BOTH "after `+`, anything"
and "after `+`, then `*`", summed into one bucket. The Rust builder reproduces
this so a divergence cannot be mistaken for a fix; `--fix-wildcard` separates
them.

**Bumping behaviour means bumping `SCHEMA`.** `c2e_web.SCHEMA` keys the disk
cache. Change how the index is built without bumping it and every run silently
reuses a stale index. It is at 14; the `splitext` fix required 13 → 14.

---

## 8. Benchmarks

`l2d_harness/` holds the fixtures — `inject_bugs.py`, `hide.py`,
`regen_key.py`, `score_l2d.py`, `cases50.json`, `key.json`. Only the JSON
fixtures are corpus-specific; the injection and scoring scripts work on any
corpus.

Rules that keep a measurement honest:

- **Never read where the bug was injected.** Predict, do not look up.
- **Turn git signals OFF for synthetic benchmarks.** The injected bug is the
  only recent change, so recency scores 20/20 and measures nothing.
- **Verify against the full vocabulary, not a sample.** A 300-token random
  sample missed that `(` was capped at 40,000 postings and reported IDENTICAL.
- **Pair cost and accuracy from ONE run.** Quoting an old accuracy beside a new
  cost is the seam a reader will pull at.

---

## 9. What is NOT in the fast path

- `thinking/` is the coding agent, a separate product.
- `Aeve_web/rank/` (`symbolic`, `align`, `evaluate`, `autotune`) is **dead** —
  no pipeline file imports it. The README describing it as Phase 2 is stale.
- `find_bug` in the agent is dead and half-broken; `runs.jsonl` shows it
  failing to import `locate_bug_fanout`.
