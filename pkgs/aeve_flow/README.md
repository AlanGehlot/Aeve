# aeve_flow

A standalone package (deliberately kept separate from Aeve's core) that
localizes and deterministically fixes the bug classes a code graph can see, and
**falls back to the normal agent** on everything else. It only ever speeds a
task up — it never gates one.

```
tree-sitter parse ─▶ hierarchical graph ─▶ overlay(big-model intent)
                          │                        │
                     (fallback if                  ├─ VALUE_DIVERGENCE ─▶ deterministic gated fix
                      untrustworthy)               ├─ MISSING          ─▶ generate (small model, gated)
                                                   └─ UNCHECKABLE      ─▶ runtime oracle (test / sanitizer)
```

## Install / use in Aeve

It's importable in place (the folder is the package). Optionally:

```bash
pip install -e aeve_flow[treesitter,llm]     # multi-lang + local models
```

The one call Aeve makes — fallback-aware, never raises:

```python
from aeve_flow import try_localize_and_fix

res = try_localize_and_fix(source, "python", intent_dict)
if res is None or res.fell_back:
    ...            # run the normal agent (unsupported lang / broken parse / nothing found)
else:
    source        = res.fixed_source     # deterministic value-fixes already applied + gated
    res.missing        # structural gaps -> generate
    res.needs_runtime  # value/logic the graph couldn't settle -> test/sanitizer
```

## What's inside

| module | role |
|--------|------|
| `cpg_ts.py` + `lang_map.json` | generic tree-sitter frontend, 7 languages as **config** (add one = a config entry). Byte-precise spans. |
| `cpg.py` | Python frontend (stdlib `ast`, exact, zero deps). |
| `overlap.py` | overlay a big-model intent onto the graph → OK / VALUE_DIVERGENCE / MISSING / UNCHECKABLE. |
| `safe_edit.py` | span-precise, validate-then-keep edits (`safe_apply`, `safe_apply_c`, `safe_insert`). Never corrupts a file. |
| `extend_map.py` | grow `lang_map.json` from real misses — **validated** before commit. |
| `intent.py` | the JSON the big model fills. |
| `adapter.py` | the Aeve seam (`try_localize_and_fix`). |
| `llm.py`, `flow.py` | pluggable big/small model roles + orchestration for the missing-code case. |

## Verify

```bash
python -m pytest aeve_flow/tests -q          # 39 tests, core needs no installs
python aeve_flow/demos/run_local.py          # value-fix on a real file
python aeve_flow/demos/run_c.py              # C: overlay + ASan (needs gcc)
python aeve_flow/demos/run_ceval.py PATH     # generic frontend on CPython ceval.c
```

## Honest scope

It catches **structural** and **pinned-value** bugs (localized by the overlay,
fixed deterministically). It is blind by design to value/logic bugs the intent
didn't pin (→ runtime test) and to memory/lifetime/UB (→ sanitizer). The C
preprocessor is not expanded (macros parse as opaque calls). None of these break
anything: unhandled cases produce a **miss** or a **reject**, never a corrupt
file, and route to the fallback. Turn savings scale with coverage; coverage
grows via the extend-tool.
