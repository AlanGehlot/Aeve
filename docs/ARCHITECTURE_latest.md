# Aeve — ARCHITECTURE (latest)

**Status of this document.** Written 2026-09-05 from a direct read of the tree at
`D:\Aeve`. It supersedes `docs/ARCHITECTURE.md`, `docs/AI_CONTEXT.md`,
`docs/PIPELINE.md` and `docs/README_AEVE.md`, all of which predate the
`aeve_reorg.bat` move and describe a layout that no longer exists (they say
`thinking/`, the tree says `pkgs/thinking/`; they say `tests/` and CI, neither is
in the tree).

**Who this is for.** An agent doing directory cleanup and code repair. Everything
below is written so that you can tell, for any file, whether it is live, parked,
or dead — and so that you do not break the two guarantees the system exists to
provide.

**Verification level.** Sections marked (READ) were verified by reading the source.
Sections marked (LISTED) come from directory listings only — contents not read.
Sections marked (INFERRED) are deductions; check before acting on them.

---

## 0. HARD RULES FOR ANY AGENT WORKING ON THIS REPO

1. **No project-specific fixes.** L2D, ha_core, ansible and the SWE-bench repos
   are test corpora. A change that helps one corpus and is not defensible for an
   arbitrary repository in an arbitrary language is a regression, not a fix. This
   applies to constants, heuristics, path handling and language special-casing.

2. **Never break presence/rank separation.** Phase 1 decides *presence* (what is
   in the candidate pool). Phase 2 decides *rank* (the order within it). Nothing
   in Phase 2 may remove a candidate; nothing probabilistic may act as a gate. A
   gate is fatal, a bonus is not.

3. **Never make a refusal into a fallback.** Where the code refuses on ambiguity
   (multiple matches, broken parse, fingerprint conflict), that refusal *is* the
   feature. Do not "improve" it by picking the best candidate.

4. **Parity before cleverness.** Several structures are byte-identical between the
   Python and Rust builders. If you touch tokenisation, the index format, or the
   scoring path, that equality is a test you must not silently break.

5. **Do not delete anything under §8 (parked code).** It is retained
   deliberately. Mark it, move it, exclude it from imports — but do not remove it
   unless explicitly told to.

6. **Do not fix by deleting a caller.** Several defects below exist because a
   second copy of a module shadowed the first. Fixing means making one copy
   canonical, not deleting whichever one errors.

---

## 1. WHAT AEVE IS

Aeve is an agentic coding tool built on one principle:

> **Give the model coordinates it can trust across turns, and refuse when you
> cannot.**

Everything else is an implementation of that.

- **Stable addressing.** `batch_of(line) = (line - 1) // 50 + 1`. The *same*
  formula appears in `pkgs/thinking/web_locator.py`, `_symbol_map` in
  `pkgs/thinking/executor.py`, and `aeve_read`. A batch label produced by the bug
  finder addresses the same region in the reader and the editor.
- **Coordinates survive edits.** `pkgs/aeve_anchor/line_journal.py` keeps a
  journal of `(stable_line, delta)` per edit and translates stable → current at
  edit time, so a batch label the model saw at turn 2 is still valid at turn 20
  with no re-read.
- **Refusal on ambiguity.** The edit layer collects *every* match and refuses when
  there is more than one, rather than taking the first. This is the measured
  difference against aider-family tools.

The bug finder is not a separate product. It is a **producer of coordinates in
the editor's coordinate system**. Evidence: `find_bug` returns source *with batch
labels* so the orchestrator can write the edit without re-reading, and it returns
that source **raw, with no line-number gutter**, because `search_block` must be
verbatim file text and a gutter would be copy-pasted into it and break every
edit.

---

## 2. REPOSITORY MAP

### 2.1 Top level (LISTED, spot-READ)

| path | what it is | status |
|---|---|---|
| `app/` | agent process: server, core loop, config, security, checkpoints | **LIVE** |
| `pkgs/` | installable packages: `thinking`, `aeve_anchor`, `aeve_graph`, `aeve_lsp`, `aeve_flow`, `memory`, `security` | **LIVE** |
| `engine/` | the token web: indexer, lexer, Rust index crates, ConceptNet flat index | **LIVE** |
| `pipeline/` | `Aeve_web/` (research harness copies), `aeve_voice/` (design only, nothing built), ConceptNet dumps | **MIXED** |
| `bench/` | SWE-bench repo checkouts + benchmark fixtures | **DATA** |
| `conf/` | `settings.json`, `settings.example.json`, `mcp_config.json` | **LIVE** |
| `data/` | `aeve_graph/`, `aeveflow_arch/`, `models/`, `polyglot_project/`, `skills/`, `src/`, `static/`, `tools/` | **MIXED (LISTED only)** |
| `docs/` | 10 markdown files, most stale — see §9 | **STALE** |
| `scripts/` | `.bat` runners, `tidy_root.ps1`, `ci-workflow-INSTALL-ME.yml` (never installed) | **LIVE/UTILITY** |
| `var/` | runtime scratch: logs, `.pytest_cache`, **`.c2e_web_files_9.pkl` (457 MB)** | **CACHE — safe to delete** |
| `vendor/` | `nvim-treesitter-master` (**required**, see §4.1), cuda/rocm/ollama runners | **REQUIRED + BALLAST** |
| `_backup/`, `_garbage_bin/`, `old_depreciated/`, `script_temp/`, `script_tmp/` | retained deliberately by the owner | **DO NOT DELETE** |
| `.venv/`, `ollama.exe` (36 MB) | environment / bundled binary, in-tree | **BALLAST** |
| `.aeve/`, `.agents/` | runtime state (checkpoints, shadow git), agent config | **RUNTIME** |

### 2.2 `app/` — the agent process (LISTED, headers READ)

| file | size | note |
|---|---|---|
| `core.py` | 99 KB | main orchestrator, pipeline, plan gate, verify loop, auto-commit |
| `core_real.py` | 113 KB | **fork of `core.py`** — see §7 |
| `core_head.py` | 6.7 KB | **fork/partial** — see §7 |
| `aeve_server.py` | 67 KB | FastAPI server, SSE timeline, slash commands |
| `security.py` | 52 KB | `safe_join`, redaction, command classification |
| `config.py` | 32 KB | settings load/merge |
| `settings_schema.py` | 18 KB | settings shape |
| `drift_guard.py` | 19 KB | |
| `checkpoints.py` | 18 KB | shadow-git checkpoint store |
| `auth.py`, `secretstore.py` | 13 KB, 10 KB | token auth, DPAPI/Fernet at-rest encryption |
| `aeve_mcp.py` | 6.5 KB | MCP server exposing Aeve's tools to other agents |
| `aeve_api.py`, `server_*.py`, `aeve_desktop.py`, `aeve_bridge.py` | — | server surface |
| `aeve_edit_cli.py`, `aeve_read_cli.py`, `tool_cli.py`, `tool_wrapper.py` | — | CLI entry points |
| `security_drm.py`, `schema.py`, `ui_types.py`, `gitops.py`, `aeve_rules.py`, `bootstrap.py` | — | small support modules |

### 2.3 `pkgs/thinking/` — the agent's brain + the localizer (READ, partial)

Largest and most mixed directory in the tree. ~120 Python modules.

**Live on the agent path:**
`executor.py` (160 KB — ReAct loop, tool dispatch, `_symbol_map`, live blackboard
monitor), `orchestrator.py`, `output_orchestrator.py`, `planner.py`, `triage.py`,
`tradeoff.py`, `llm.py`, `ratelimit.py`, `prompts.py`, `prompt_loader.py`,
`tools.py`, `tool_registry.py`, `tool_schema.py`, `tools_json/*.json` (31 tool
schemas), `prompts_json/*.json`, `scope_guard.py`, `run_state.py`, `shell.py`,
`portable_cmds.py`, `verify.py`, `hooks.py`, `mcp_client.py`, `mcp_defer.py`,
`lsp_client.py`, `patch_tool.py`, `budget.py`, `context_budget.py`,
`model_router.py`, `profiler.py`, `diagnostics.py`, `plugin_manager.py`,
`artifacts.py`, `vision.py`, `clarify.py`, `completion.py`, `active_set.py`.

**Live on the localization path:**
`web_locator.py` (62 KB — `candidate_functions`, the one call that matters),
`filesel.py`, `linker.py`, `tsgraph.py`, `cpg.py`, `hybrid.py`, `evidence.py`,
`expand.py`, `swap.py`, `meaning.py`, `prose.py`, `conceptnet.py`, `gitsig.py`,
`fastbuild.py`, `semantic_index.py`, `summary_cache.py`, `code_summary.py`.

**Harness, not product:**
`rig.py` (45 KB — the run harness; monkeypatches `c2e_web.Web.bridge` and
`Web.land_english` at import), `swe/` (`assemble.py`, `stage_b.py`, `drive.py`,
`scout.py`, `meta.py`, `recall.py`), `exp*.py`, `diag*.py`, `best*.py`,
`run_cn.py`, `why.py`, `agg.py`, `coverage.py`, `final.py`, `payload.py`,
`swap.py` callers, `dump_lines.py`, `vars_ab.py`, `cmp_bridge.py`.

**Parked / superseded:** `localize.py` (64 KB), `bug_locator.py` (18.5 KB — the
"guess a search signature" lane that `web_locator` replaced), `auditor.py`
(55 KB), `fixer.py`, `reviewer.py`, `crossfile.py`, `canonical_diff.py`,
`fingerprint.py`, `invariants.py`, `dag_verify.py`, `smells_ts.py`, `snapshot.py`,
`sigcheck.py`, `evidence_tree.py`, `dualgate.py`, `blast.py`, `prompts_patched.py`.

**Artifacts that should not be in a source directory:**
`generated_lines.md` (2.5 MB), `.fastcache/` (**112 MB**: `cn-ha_core-v.pkl`
75.8 MB — dead, from a per-corpus pickle scheme that no longer exists;
`linker-*.pkl` 22 MB; `prose-*.pkl` 14 MB), `out/` (prompt/reply dumps),
`logs/`, `top50.json`, `vocab_list.txt`, `llm_expansions.json`, `l2d_blind/`,
`ha/`.

### 2.4 `pkgs/aeve_anchor/` — the edit layer (READ in full)

The most disciplined code in the repository. Do not "simplify" it.

| file | role |
|---|---|
| `line_journal.py` | stable batch coordinates; `apply_batched_edit`, `locate`, whitespace-flexible matching ported from aider but **refusing on >1 match** |
| `markers.py` | tree-sitter AST markers, deterministic 6-hex ids from `md5(unit_type:qual_name)`; `insert_markers` (physical) and `list_markers` (virtual) |
| `edit_applier.py` | `apply_edit` — resolve → fingerprint lock → fuzzy fallback with confirmation |
| `resolver.py` | marker id → `MarkerInfo`, `ambiguous` on duplicate |
| `fingerprint.py` | content fingerprint + `apply_edit_with_lock` |
| `fuzzy_fallback.py` | `SequenceMatcher` scoring, threshold 0.90 (<100 chars) / 0.70, **collision guard: runner-up within 0.05 → no_match** |
| `context_bundler.py` | imports + dependency skeletons + target body (the token-saving bundle) |
| `skeleton.py`, `symbol_table.py`, `fswrite.py`, `config.py`, `prompt.py`, `cli.py`, `mcp_server.py` | support |
| `queries/*.scm` | tags queries per language |

### 2.5 `engine/` — the token web (READ)

| file | lines | role |
|---|---|---|
| `c2e_web.py` | 4,119 | **the indexer.** Lexing, the `Web` class, all index structures, `compose` (the scan), `oddity`, generation. See §4. |
| `c2e_scm.py` | 280 | parses nvim-treesitter `highlights.scm` **as text** to build per-language alphabets — no tree-sitter runtime needed for this |
| `c2e_terms.py` | 158 | `split_identifier`, `query_terms` (stopword/scaffold/judgement filters), `source_files` |
| `vocab.py` | 142 | component vocabulary; the `V` ast visitor is **kept for reference and on no path** — `build()` defers to `linker` |
| `c2e_index/` | — | **the Rust index.** `Cargo.toml`, `src/{format,main,read,score}.rs`, `emit.py` (Python tokenises and streams records), `webindex.py` (mmap reader, no deps) |
| `c2e_build/` | — | second Rust crate: `src/{agg,build,decl,fcache,main,tok}.rs` |
| `cn_index.py` | 139 | ConceptNet as a flat mmap file (`AEVECN01`), weight-sorted adjacency so `top(k)` is a slice |
| `rust_web.py`, `rust_compose.py`, `rust_paths.py`, `c2e_rustload.py` | — | Python side of the Rust index |
| `c2e_embed.py`, `semantic_search.py`, `fuzzy_logic_search.py` | — | embedding/semantic lanes |
| `c2e_llm.py`, `llm_expand.py`, `llm_hyde.py`, `func_prompts.py`, `build_prompts.py`, `make_plans.py` | — | LLM-side helpers; `llm_hyde.py` is an explicitly-labelled **stand-in for a model call** |
| `bug_locator.py` | 339 | the old "invent a search signature" lane — superseded by `web_locator.py` |
| `c2e_lexicon.py` (933), `c2e_graph.py` (845) | — | **imported by nothing.** Verified by grep. |
| `holdout_symptoms.py`, `mirror_repo.py`, `pack_ha_core.py`, `slice_conceptnet.py`, `generate_lang_map.py`, `dir_pick.py`, `c2e_summary.py`, `c2e_tee.py` | — | corpus/eval utilities |

### 2.6 `pipeline/Aeve_web/` — harness copies (READ, partial)

Contains near-duplicates of `pkgs/thinking` modules: `rig.py`, `assemble.py`,
`linker.py`, `tsgraph.py`, `cpg.py`, `hybrid.py`, `evidence.py`, `expand.py`,
`swap.py`, `meaning.py`, `prose.py`, `conceptnet.py`, `scout.py`, `stage_b.py`,
`meta.py`, `drive.py`, plus `rank_decapricated/` (12 modules, ~250 KB, superseded
ranking experiments) and 244 `.npz` + 239 `.ids` cached arrays.

`pipeline/Aeve_web/web_locator.py` is a **shim** that rebinds to
`pkgs/thinking/web_locator.py` through `sys.modules`, so both import paths are the
same module object and cannot drift. The other duplicates have **no such shim**.

---

## 3. THE TWO LIVE PATHS

### 3.1 Agent path (product)

```
user turn
  → triage.py            CHAT | TASK, and DIRECT | DELIBERATE   (0 model calls on obvious turns)
  → memory/              working + long-term retrieval
  → orchestrator.py      research + tradeoff (skipped when self-contained)
  → planner.py           file-by-file plan; plan gate for approve/adjust/cancel
  → executor.py          ReAct loop, tool dispatch, DAG/blackboard for greenfield
  → verify.py            syntax check + project test/build command, bounded fix loop
  → gitops.py            scoped auto-commit
```

Checkpoints are taken at task start and before every batch of edits, into a
shadow git repo under `.aeve/checkpoints`. The project's own `.git` is never
touched.

### 3.2 Localization path (`find_bug`)

```
report text
  → c2e_web.english_words          re.findall [a-z]+, drop <=3-char stopwords
  → Web.scope_of                   first sentence word matching a path = the component
  → Web.land_english               English -> {token: weight}
       rule 1  in-scope AND rare (post/n <= 0.01)      -> 1.0
       rule 2  in vocab, not rare                       -> 0.9, and bridged
       bridge  _morph -> WordNet/ConceptNet, KEPT ONLY IF THE CORPUS SPEAKS IT
       whole[w] identifiers                             -> 0.9 x base
       land_struct / derive_bridge                      -> 0.55 x strength
  → Web.compose                    the scan; per line:
       hit = sorted(t for t in set(seq) if t in landed)      [sorted for float determinism]
       w   = SUM landed[t] * min(idf(t),6) * tok_weight(t) / (1 + 0.06*len(seq))
       sc  = w + 3.0 * oddity(seq)
  → func_p                         group lines by (file, enclosing def), fs = SUM sc / count^p
  → cap at 900 functions           _MAX_FUNCS, ordered by score before cutting
  → shortlist                      ONE fast-tier model call over function NAMES
  → return                         top functions' SOURCE, raw, with batch labels
```

**Measured properties (from source comments, not re-verified here):** 930,143
candidate lines → 71,071 functions (13:1); median case ~143 functions, ~1,600
prompt tokens; presence of the true line 20/20 on ha_core, 48/48 on ansible
held-out; on SWE-bench, 10k+ files → 900 functions at ~99% presence. Known
weakness: **depth** — only 7/20 reach the printed top 50.

**Consequence for design:** presence is effectively solved; the open problem is
rank within the pool. The current product answer is to hand the agent the whole
900 plus ripgrep/read tools rather than truncate.

### 3.3 Edit path

```
model issues aeve_edit {file, batches, search_block, replace_block}
  → line_journal.batch_to_current_slice     stable batches -> current line slice
  → _find_matches                           perfect matches preferred; whitespace-flexible only if none
       0 matches  -> locate() says which batch it IS in, then fail
       >1 matches -> REFUSE
  → _commit                                 splice, fswrite atomic replace, record drift
```

Alternative marker path (`edit_applier.apply_edit`): resolve marker id →
fingerprint lock → on `not_found`, structural fuzzy match over *all* addressable
units with a confirmation callback. Broken AST, undecodable file, or fingerprint
conflict all **refuse**; they do not fall back to whole-file patching.

---

## 4. THE INDEX (`engine/c2e_web.py`)

### 4.1 Lexing

`_rules_for()` (`:175`) builds a per-language alphabet by parsing nvim-treesitter
`highlights.scm` **as text** via `c2e_scm.load` — no tree-sitter runtime. This is
why `vendor/nvim-treesitter-master` is **required**, not ballast:
`c2e_web.py:287` raises `SystemExit` if the queries directory cannot be found.

`_tok_re` (`:157`) compiles `name | num | str | op`, with the op branch
length-sorted descending so `===` beats `==` beats `=`.

Four per-occurrence token subclasses, all comparing and hashing equal to their
plain string:

| class | line | meaning |
|---|---|---|
| `SPiece` | 625 | a word lifted out of a string literal — excluded from all syntax statistics |
| `CapKw` | 630 | `Exec`, `Type` — keyword spelling, capital source; never tested as a keyword |
| `CasedName` | 638 | lowercased name that remembers `.orig`, so the camelCase seam survives |
| `NumTok` | 661 | `#num` with `.val` = the literal as written |

`_strip` (`:455`) removes comments/docstrings **without moving line numbers**.

### 4.2 Structures built by `Web.build` (`:1186`)

| name | line | holds |
|---|---|---|
| `lines` | 1247 | `(file_id, line_no, tuple[token])` — **the unit of storage** |
| `lindex` | 1249 | token → line ids, **capped at 40,000** |
| `post` | 1252 | token → `(file_id, line_no)` postings, **capped at 40,000** |
| `df` | 1243 | token → document frequency, **uncapped** — exists *because* `post` saturates |
| `vocab` | 1307 | token → corpus term frequency |
| `whole` | 1314 | subword piece → containing identifiers. **This is the English→code seam.** |
| `contains` / `container` | 1285-1288 | parse-tree containment (class → methods, `self.x`), from `declared_in` |
| `pscope` | 1279 | path word → files (pruned at >20% share, `:1447`) |
| `scope_files` / `fscope` | 1289-1291 | path words ∪ class/def names |
| `swapctx` | 1389 | `(left,right)` → Counter of the SWAPPABLE token written there, **plus materialised `(l,"*")` and `("*",r)` back-off keys**; pruned under 8 |
| `omitctx` | 1393 | same for OMITTABLE keywords, **plus a `GAP` pass** (`:1408`) counting "the corpus wrote nothing here"; pruned under 12 |
| `numctx` | 1397 | same for numeric literals, as written; pruned under 8 |
| `kw_ident` | 1366 | keywords this corpus demonstrably uses as identifiers; subtracted from `omitctx` |
| `tok_class` / `tok_weight` | 375 / 414 | ident 1.0, op 1.0, lit 0.5, keyword 0.25, short(≤2) 0.25, punct 0.0, `#str` forced 0.0 |
| `adj` / `cooc` | 1309 / 1321 | bigrams / PMI windows — **empty in production** (`web_locator` builds with `cooc=False`) |
| `scope` / `owner` | 1300 | token_scope only; **measured harmful** (median rank 5,611 → 9,842) |
| `part` | 1090 | **declared, never written, still pickled** |

### 4.3 Oddity (`oddity_parts`, `:1805`)

Three channels, all "what does this corpus usually put in this slot":

```
omission (adjacent pair):    p = ctx[GAP]/tot     surprise if p <= 0.15
insertion (exact pair only): p = ctx[t]/tot       keyword present where corpus writes none
swap:                        fam = tokens the corpus writes in this slot; p = ctx[t]/tot
numeric:                     p = ctx[t.val]/tot, only if one value holds >= 50% of the slot
part = discount * -log(max(p, 1/(tot+1)))
```

`_ctx` (`:1785`) backs off: exact `(l,r)` at discount 1.0, else `(l,"*")` at 0.6,
else `("*",r)` at 0.6; first key reaching `min_seen=8` wins.

### 4.4 Generation

`gen_heads` (`:2665`) builds, per token, the successor set covering the top
`mass` of probability **with the query's landed tokens boosted**
(`c * (1.0 + boost * landed[w])`) — the corpus's own successor distribution,
conditioned on the complaint. `grow` (`:3258`) walks that adjacency with
lookahead support and abandons a branch that goes `lookahead` steps without
supporting the query. `generate` (`:3314`) seeds on the rarest wanted tokens.
`select_seq` (`:3085`) matches synthesized sequences against real lines **in
order**, skipping freely, with punctuation at weight 0.

**The generated line is a probe, not a prediction.** Its objective is coverage of
the candidate pool, not correctness as a line. Do not "improve" it toward exact
line prediction.

### 4.5 Rust index

`emit.py | c2e_index build index.bin`. Holds ONE FILE at a time — peak 32 MB on a
751-file corpus against 2,621 MB for the Python builder.

Measured on `cc/` (751 files, 24,186 tokens, 147,110 lines):

| | Python | Rust |
|---|---|---|
| build | 43 s | 1.9 s |
| peak memory | 2,621 MB | 32 MB |
| open | 43 s | 0.1 ms |
| size | ~25 MB pickle | 12.3 MB |

Every structure verifies **byte-identical**: `post`, `lindex`, `lines`, `vocab`,
`df`, token class/weight, `swapctx`, `omitctx`, `numctx`, `pscope`,
`scope_files`, `whole`, `contains`. **Preserve this.**

ConceptNet flat index (`AEVECN01`, `cn_index.py`): 39.7 MB on disk, 7.0 s to
build once, maps in 0.05 ms / 0.3 MB, against 19.7 s / +489 MB to parse the gz or
2.9 s / +552 MB to unpickle. Lives in `~/.aeve/cn/`.

---

## 5. INVARIANTS

Break any of these and the system stops being what it is.

1. **Presence is decided once, in Phase 1.** Nothing downstream may remove a
   candidate. `dirs` is the only true gate in the system and it is a known
   violation (§6.1).
2. **Rule two: an expansion survives only if this corpus speaks it.**
   `rig.py:380`, `if nb in self.vocab or nb in self.whole`. Closed-world
   expansion — the ontology may never introduce vocabulary the corpus lacks.
3. **The batch formula is shared.** `(line - 1) // 50 + 1` in `web_locator`,
   `_symbol_map` and `aeve_read`. If you change `_BATCH` you must change all
   three or every label silently addresses the wrong region.
4. **`find_bug` returns raw source.** No gutter, no line-number prefix. The
   flagged line numbers go in the header. A gutter gets copy-pasted into
   `search_block` and every edit fails to match.
5. **The edit layer refuses on ambiguity.** More than one match → fail. Broken
   AST → fail. Undecodable → fail. Fingerprint conflict → fail. `widen` is a
   bounded retry that still refuses.
6. **`locate()` names where the block IS.** Not only where it is not. Without it
   the model's cheapest next move is to widen the search itself, "which is how a
   scoped editor turns into an unscoped one."
7. **Python and Rust index structures are byte-identical.** §4.5.

---

## 6. KNOWN DEFECTS

Ordered by severity. All verified by reading the source.

### 6.1 Correctness

| # | location | defect |
|---|---|---|
| C1 | `c2e_web.py:2121` | `path_files` does `f.lower()[:-3]` on the **whole path** — `Button.svelte` → `Button.sve`, `input_handler.h` → `input_handle`. The build loop fixed exactly this at `:1261-1274` with `os.path.splitext`; this copy was never updated. `scope_of` calls it on **every query**. Fixing changes scoping results — it is not parity-preserving. |
| C2 | `c2e_web.py:1665`, `:2523`, `:2657` | `stated`, `land_english`'s rarity test and `rare_nouns` all read `len(self.post[t])/n`, but `post` **saturates at 40,000** — which is why `df` exists (`Web.__init__` comment, `:1141`). On a large corpus every common token reports the same df. Use `df`. |
| C3 | `c2e_web.py:1219-1225` | `KEYWORD`/`PUNCT`/`SWAPPABLE`/`OMITTABLE` are **module globals** mutated during build, and `Web.STRUCTURE` is assigned on the **class**. `tok_class`, `tok_weight` and `split_ident` read them. Consequences: (a) corpus **file order changes the index**; (b) `Web.load` (`:1524`) never re-unions, so **a cache-hit run classifies tokens differently from a cache-miss run**. Fix: compute the alphabet in a pre-pass over all extensions, store it in the index, thread it through immutably. |
| C4 | `pkgs/thinking/swap.py:59` | `sorted(web.bridge(word, 6), key=lambda x: -web.bridge(word, 6)[x])` calls `bridge` again **on every comparison** — O(n log n) mmap lookups where one would do. Hoist it. |
| C5 | `pkgs/thinking/swap.py` `_usable` | reads `web.post` — same saturation family as C2. |
| C6 | `c2e_web.py:1735`, `:3906` | `emit` and `experiments` call `line_tokens(text)` **without a path**, so they tokenise with `C2E_LANG` (default python) regardless of the file's real language. |
| C7 | `c2e_web.py:3441` vs `:2840` | `trace_case` prints `2 x oddity` while `compose` computes `3.0 * odd`. Cosmetic, but it misleads anyone validating the scorer. |
| C8 | `pkgs/thinking/swe/assemble.py:787` | `f_ok = mf.endswith(wf) or wf.endswith(mf)` — unanchored, bidirectional suffix match with no path-separator boundary. `models.py` matches `django/db/models.py`, and so does `els.py`. |
| C9 | `pkgs/thinking/swe/assemble.py:785` vs `:462-467` | `score()` reads `g.get("file")` off the outer dict, but `p2_head` instructs the model to return `{"0": {"bugs": [{...}]}}`. `first_bug()` exists at `:87` and is used only for the round-1 replay. The staged scorer is inconsistent with the staged prompt. |
| C10 | `pkgs/thinking/swe/assemble.py:747` | `prompt_files` — documented as running "on every scoring pass", discarding answers that name a file the prompt never contained — **is called nowhere.** Its own docstring records a measured 4-of-19 contamination rate that it therefore does not screen. |
| C11 | `pkgs/thinking/swe/assemble.py:788` | `fn_ok` (function-level match) is computed and then never stored or printed. The headline metric is file-level only. |
| C12 | `rig.py:938` | prints `{presence}/20` regardless of `len(CASES)`. A 50-case run logs "37/20". |
| C13 | `pkgs/thinking/swe/assemble.py:391,395` | `_repo()` takes no case argument and `_web()` caches one `Web` in a module global, so pass 2 reads every case's source from one directory — wrong on a multi-repo benchmark unless the driver re-execs per repo. |

### 6.2 Determinism (also the Rust-port hazard list)

| # | location | defect |
|---|---|---|
| D1 | `c2e_web.py:1897-1909` (and `:1861`, `:1872`, `:1886`) | `usual = max(fam2, key=lambda x: ctx.get(x, 0))` over a `Counter`. On a count tie `max` returns the **first inserted**; if that is `t`, the position is silently **dropped** and contributes nothing to oddity — which is ×3 in the final score. Needs an explicit `(count, token)` tiebreak or key-sorted storage. **Highest-priority determinism fix.** |
| D2 | `c2e_web.py:1777` (`emit`), `:3187` (`select_seq`) | float sum over an **unsorted set** — `PYTHONHASHSEED`-dependent today. `compose` was fixed for this at `:2796` (`hit = sorted(...)`, with a comment recording 17 of the top 900 rows moving between runs); these two were not. |
| D3 | `c2e_web.py:2969-2978`, `:1965`, `:3255`, `:3329`, `:3205` | Final ordering relies on Python's **stable sort over an insertion-ordered dict**, so equal scores resolve to corpus order. Ties are common (the file's own note at `:3690`). `sort_unstable` over a hash map reshuffles whole tie blocks. |
| D4 | `c2e_web.py:2540-2545`, `:1631`, `:1608`, `:1568-1570`, `:2694-2701`, `:2905`, `:3294` | Order-dependent truncations: which identifiers survive a 4,000 cap, `most_common` tie order, WordNet iteration order feeding a top-k. |
| D5 | `c2e_web.py:1697-1700` | `pool` is a set; seed order ties break by set iteration order, and the walk has a budget — so *which sites get visited* varies per run. (`emit` is off the production path; port correctly or delete.) |
| D6 | `c2e_web.py:952`, `:967` | `def_to_scope` is a dict keyed by tree-sitter **Node objects**; `sorted_defs` breaks size ties by insertion order. Different capture order → different `func_of` → different `func_p` grouping. |

### 6.3 Layering / architecture

| # | where | issue |
|---|---|---|
| A1 | `scout.py` → `rig.py:735` | An LLM runs **before** presence and hands down a `dirs` **gate**. This violates invariant 1. `docs/PIPELINE.md` §7 records 13/20 targets destroyed when `dirs` came back empty. Either always run with `dir_w > 0` (a prior, not a gate) or remove scout from before Phase 1. |
| A2 | `c2e_web.py:2840` | `sc = w + 3.0 * odd` glues "likely given the report" to "unlikely given the corpus" with a fitted constant. The design believes a **contrast**: `log P(line\|query) - log P(line\|corpus)`, which is parameter-free. |
| A3 | system-wide | `find_bug` **cannot say "I don't know."** It returns 900 functions whether presence for this report is 99% or 0%. No confidence signal crosses Phase 1 → agent. Every other layer refuses; presence can only succeed. The signal exists and is cheap: flat landed-weight distribution, no strongly-landed candidate, `scope_of` finding no component. |
| A4 | `pkgs/thinking` | Eight mechanisms answer "what else could this word be" — `_morph`, WordNet, ConceptNet, `whole`, `prose`, `meaning`, `derive_bridge`, `llm_w` — each max-merged with its own constant and no arbiter. |
| A5 | `pkgs/thinking/*` | Refusal discipline is implemented in the edit layer and **absent from the retrieval layer**, which fails soft everywhere (C1, C2, D1, D2). |

### 6.4 Hardcoded paths (all as fallbacks after env vars, but they fire silently)

- `rig.py:65` — `"/mnt/user-data/uploads/Aeve"` in the ConceptNet search roots,
  inside a function whose own docstring says "NEVER a hardcoded absolute path".
- `"/home/claude/work/thinking"` at `stage_b.py:28`, `swe/assemble.py:327,402,605`,
  `pipeline/Aeve_web/assemble.py:364,439,642`, `scout.py:112`.

`scout.py:100-108` documents this exact failure class costing a measured run.

---

## 7. DUPLICATE AND FORKED FILES

The one place where behaviour depends on import order. `pkgs/thinking/expand.py`'s
docstring records this having actually happened: a caller that imported
`web_locator` without importing `rig` silently got no expansion at all, and
nothing said so.

| duplicated thing | copies | canonical | note |
|---|---|---|---|
| `web_locator.py` | `pkgs/thinking/`, `pipeline/Aeve_web/` | `pkgs/thinking/` | **already solved** — the `Aeve_web` copy is a `sys.modules` shim so both paths are the same object |
| `rig.py` | `pkgs/thinking/`, `pipeline/Aeve_web/` | **undetermined** | two copies on PYTHONPATH; the ConceptNet cache note records that *which copy got imported* decided whether a 27 s build had already happened |
| `assemble.py` | `pkgs/thinking/swe/`, `pipeline/Aeve_web/` | **undetermined** | differ only by `CASES` → `_cases()` lazy load plus `repo_of` |
| `linker.py`, `tsgraph.py`, `cpg.py`, `hybrid.py`, `evidence.py`, `expand.py`, `swap.py`, `meaning.py`, `prose.py`, `conceptnet.py` | `pkgs/thinking/`, `pipeline/Aeve_web/` | **undetermined** | same-name modules in two import roots |
| `core.py` / `core_real.py` / `core_head.py` | `app/` | **undetermined** | 99 KB / 113 KB / 6.7 KB |
| `prompts.py` / `prompts_patched.py` | `pkgs/thinking/` | **undetermined** | |
| `file_tokens` / `line_tokens` | `c2e_web.py:687,732` | — | byte-identical twins, duplicated code |

**Recommended resolution pattern:** make `pkgs/` canonical for everything, and
convert each `pipeline/Aeve_web/` duplicate into a `sys.modules` shim exactly as
`web_locator.py` already is. That preserves the harness's import paths, removes
drift, and is the pattern the codebase already chose once.

---

## 8. PARKED CODE — RETAINED DELIBERATELY, DO NOT DELETE

The owner keeps these for possible later use. Mark and isolate; do not remove.

**Directories:** `_backup/`, `_garbage_bin/`, `old_depreciated/`, `script_temp/`,
`script_tmp/`, `pipeline/Aeve_web/rank_decapricated/`.

**Modules off every live path:**

| module | evidence it is off-path |
|---|---|
| `engine/c2e_lexicon.py`, `engine/c2e_graph.py` | imported by nothing (grep-verified) |
| `c2e_web.Web.scope` / `owner` (`:1300`) | measured harmful — median rank 5,611 → 9,842 |
| `c2e_web.adj` / `cooc` (`:1309`, `:1321`) | `web_locator` builds with `cooc=False`, so both are empty in production — **note that `grow`/`generate` read `self.adj` and would get an empty table** |
| `c2e_web.Web.part` (`:1090`) | declared, never written, still pickled at `:1504` |
| `c2e_web._DOCSTR` (`:446`) | dead; also uses a backreference the Rust `regex` crate cannot compile |
| `c2e_web.emit` (`:1673`), `select` (`:3208`), `select_seq` (`:3085`), `grow`/`generate` (`:3258`, `:3314`) | off the production path |
| `c2e_web.gen_agree` (`:2716`) | measured useless — "fluency is a property of all code and separates nothing" |
| `vocab.V` visitor | "kept for reference and is no longer on any path" (its own docstring) |
| `engine/bug_locator.py`, `pkgs/thinking/bug_locator.py` | superseded by `web_locator.py` |
| `pkgs/thinking/localize.py`, `auditor.py`, `fixer.py`, `reviewer.py`, `crossfile.py`, `canonical_diff.py`, `invariants.py`, `dag_verify.py`, `smells_ts.py`, `sigcheck.py`, `snapshot.py`, `evidence_tree.py`, `dualgate.py`, `blast.py` | superseded / experimental |

**What "mark and isolate" should mean:** a `STATUS:` header line in each file
(`live` / `parked, superseded by X` / `dead, retained`), and removal from the
import path (a `_parked/` subpackage, or an explicit exclusion) so the live
subset is discoverable. The cost of this code today is not disk — it is that the
executing subset of the repository cannot be determined by reading it.

---

## 9. STALE DOCUMENTATION

`docs/AI_CONTEXT.md` opens with "New AI chat agents should read this file to
immediately understand the project structure", which makes staleness here an
active hazard: it is a stale *instruction*, not just a stale description.

| file | known-wrong content |
|---|---|
| `README.md` | claims ~215 tests and CI on Ubuntu + Windows. There is **no `tests/`** at root and **no `.github/`**; `scripts/ci-workflow-INSTALL-ME.yml` was never installed. |
| `docs/AI_CONTEXT.md` | points at a `thinking/` layout the reorg moved to `pkgs/thinking/`; states `core.py` and `planner.py` are hot-patched to force `_is_build = True` / `wants_plan = True` "for testing" — verify whether that is still true before acting on it. |
| `docs/PIPELINE.md` | describes the pre-reorg root layout (`c2e_web.py` at project root, `Aeve_web\`, `l2d_harness\`). |
| `docs/BENCHMARK_RESULTS.md` | the Exercism table's header says "Zero Human Intervention / Blind Testing (No test leakage)" while individual rows say "Manual fix on Attempt 2", "Ignored rules to peek at test strings", and one row is counted after exceeding the stated 2-attempt limit. Header and rows contradict each other; the header is the part that is wrong. |
| `docs/ARCHITECTURE.md`, `docs/README_AEVE.md`, `docs/WEB_ARCHITECTURE.md`, `docs/C2E_ARCHITECTURE.md`, `docs/HANDOVER.md`, `docs/AEVE_REVIEW_2026-08-20.md`, `docs/end_list.md` | pre-reorg; not individually audited |

**Recommended:** add a `STATUS:` line to the top of each (`current` /
`superseded by X` / `historical — do not act on`). Do not delete; the archaeology
is wanted.

---

## 10. KNOBS

~40 environment-overridable constants, each defaulted to a value chosen against
the same 14–20 benchmark cases. The owner states these are test scaffolding and
will be removed.

Non-exhaustive: `_ORDER_N=400` (`rig.py:75`), `_MAX_FUNCS=900`
(`web_locator.py`), `SWE_KEEP=400`, `SWE_DIFFUSE=0.10` (`stage_b.py:58`),
`seam_w=0.81` (`rig.py:500`), `rrf_k=20.0` (`rig.py:802`), `gate_defs_max=2`
(`rig.py:679`), `TOPN=10`, `POOLN=50`, `FILES_KEEP=5`, `BRIDGE_IDENTS=600`,
`TREE_FACTS=8` (`assemble.py:13-23`), `WEIGHTS=(4,2,1)` (`:191`),
`P2_SHARE=(4,2,2,1,1)` (`:386`), `P2_HALO=4`, `P2_BUDGET_TOK=4000` (`:383`),
`3.0` oddity weight (`c2e_web.py:2840`), `cn_w`, `cn_k`, `bridge_src`,
`bridge_tight`, `llm_w`, `llm_fill_only`, `nquery`, `swap_k`, `expand_real`,
`expand_syn`, `expand_k`, `min_hit`, `close`, `frac_w`, `LINK_W`, `dir_w`,
`prefer_w`, `prior_w`, `scope_fallback`.

**Two of these encode a resolved decision and should become structure, not
settings:**

- `expand.CONFIG["syn"] == 1` is a **measured-wrong** reachable state (its own
  docstring: mode 1 scores 513 against mode 0's 326). It should not exist.
- `dirs` as a hard gate (`dir_w == 0`, the default) is measured catastrophic when
  `dirs` is empty. Either default `dir_w > 0` or remove the gate path.

Current defaults ship expansion **off**: `expand_real=0`, `expand_syn=0`,
`nquery=1`.

---

## 11. CLEANUP RULES OF ENGAGEMENT

**Safe to delete outright** (regenerable caches and artifacts):

- `var/.c2e_web_files_9.pkl` — 457 MB
- `pkgs/thinking/.fastcache/cn-ha_core-v.pkl` — 75.8 MB, dead scheme
- `pkgs/thinking/.fastcache/linker-*.pkl`, `prose-*.pkl` — regenerable
- `pipeline/Aeve_web/.fastcache/cn-*.bin` — at the old address; `~/.aeve/cn/` is
  the new one
- all `__pycache__/`, `*.pyc`, `.pytest_cache/`
- `pkgs/thinking/generated_lines.md` — 2.5 MB of dumped output
- `pkgs/thinking/out/` prompt/reply dumps, `pkgs/thinking/logs/`

**Move out of source directories, do not delete:** `top50.json`,
`vocab_list.txt`, `llm_expansions.json`, `l2d_blind/`, `ha/`, the 244 `.npz` +
239 `.ids` under `pipeline/Aeve_web/`, `pipeline/conceptnet-*.csv.gz` (554 MB
total), `ollama.exe`.

**Required — do not touch:** `vendor/nvim-treesitter-master` (the lexer parses
its `highlights.scm` files as text; `c2e_web.py:287` exits without it),
`conf/settings.json`, `.aeve/`.

**Order of work:**

1. Add `STATUS:` headers to `docs/*.md` (§9). Cheapest, and it stops the next
   agent inheriting wrong instructions.
2. Delete the regenerable caches (§11 list above).
3. Resolve the duplicates (§7) using the `sys.modules` shim pattern already used
   for `web_locator.py`. **Determine the canonical copy by checking which one the
   entry points import — do not guess.**
4. Fix C1, C2, C3 (§6.1). C3 is the largest: it makes "the index" a well-defined
   object.
5. Fix D1, then D2 and D3 (§6.2). D1 changes scores; D2/D3 make runs
   reproducible.
6. Mark parked code (§8) with `STATUS:` headers and move it off the import path.
7. Fix the hardcoded container paths (§6.4).
8. Leave A1–A5 (§6.3) alone — those are design decisions, not cleanup, and they
   need the owner.

**Do not:**

- delete anything in §8
- change `_BATCH`, the batch formula, or the raw-source contract (§5.3, §5.4)
- turn any refusal into a fallback (§5.5)
- add a special case for `.py`, for L2D, or for any single corpus
- "fix" the generation stage toward exact line prediction (§4.4)
- break Python↔Rust structure equality (§4.5)

---

## 12. OPEN DESIGN QUESTIONS (owner's, not cleanup)

Recorded so they are not accidentally "fixed" by a cleanup pass.

1. **Rank within the pool.** Presence is ~solved (99% at 900); depth is not
   (7/20 into the top 50). Current product answer: hand the agent all 900 plus
   tools rather than truncate.
2. **The score should be a contrast, not a sum** (A2).
3. **The pool should carry its confidence** (A3).
4. **Expansion should be conditional, not standing.** Every expansion mechanism
   is an *admission* mechanism running in a regime with ~1% of admission headroom
   left, which is why they all measure as noise — this is structural, not a
   property of ConceptNet.
5. **The ~1% failure class is structurally distinct.** A report that lands
   nothing has no lexical path by construction; the meaning is carried
   structurally (`lowlinks`, `strongconnect`). It needs its own path, not a
   weighted contribution to the shared one.
6. **Ontology choice.** `conceptnet.py`'s own header documents that ConceptNet
   carries everyday senses and not software senses (`bot`→robot/botnet, never
   `ai`). `bridge_src` (`rig.py:347`) already makes the ontology pluggable.
7. **The Rust port.** Port order by payoff: `oddity_parts` (pure integer math,
   easiest exact-parity target) → `compose` (the 18–23× win) → `lines` as
   `Vec<u32>` + offsets (206 MB → ~10 MB) → `Web.build`'s three post-passes.
   **Do not fuse the GAP pass** (`:1408`) into the first pass: it counts GAP only
   for keys already present, so fusing changes the key set and therefore the
   probabilities.
