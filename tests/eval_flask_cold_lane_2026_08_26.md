# Cold-lane funnel — recall eval on bug-planted Flask — 2026-08-26

Alan planted bugs into a real Flask checkout (`…/test2/test3/flask`, v3.2.0.dev) and
asked whether the cold-lane funnel, given a symptom prompt, localizes to ALL of them.
Ran the real pipeline headless in the cloud (device_bash was down) against a staged
copy; scored recall vs ground truth. Did NOT modify his machine.

## Ground truth (buggy Flask vs reference `pallets/flask` main)

- **100 planted semantic inversions** across 14 files → **66 bug-containing functions**
  (of 359 indexed). Categories: 83 `is not None`→`is None` (inverted None checks),
  11 `return True`→`return False` (backwards booleans), 6 `except Exception`→
  `except ValueError` (exception mismatch). Detector validated: only 2 unclassified
  changed lines, both a `# type: ignore` comment drift — no missed bug category.
- Plus **98 `if 1 == 2: break`** injected across 18 files — inert (1==2 never true) but a
  hard SyntaxError wherever it landed outside a loop (blocks import). Stripped before the
  eval so the tree parses; not counted as findable logic bugs.

## Pipeline as run

Real Aeve modules: `canonical_diff.function_units` (tree-sitter), `synonyms` (thesaurus
+ WordNet, repo-filtered), `code_summary`, `_rank_lexical`, `_fuse_ranks`, and the exact
**ONNX INT8 jina embedder** Alan just configured (`_rank_vector` logic reproduced).
TRANSLATE hints derived only from the prompt. No cheating from ground truth.

## Result — recall over the 66 bug functions

| K | Lexical | Vector (ONNX INT8) | Fused (RRF) = on-machine |
|---|---|---|---|
| @10  | 8%  | 5%  | 9%  |
| @20  | 11% | 9%  | 11% |
| @30  | 18% | 12% | 17% |
| @50  | 29% | 24% | 24% |
| @100 | 53% | 41% | 50% |

Median bug-function rank — lexical **88**, vector **155**, fused **112**.
Retrieval: **66/66 (100%) surfaced with score>0**; prefilter dropped **0** bug files.

## The finding

1. **Retrieval is complete; ranking is the ceiling.** Every bug function is in the
   candidate pool (100%) and every bug file survives the prefilter — nothing is invisible
   to the funnel. But neither lexical nor semantic ranking concentrates them near the top.
2. **The semantic layer can't help here, by construction.** An inverted `is None`/`is not
   None` or `True`/`False` embeds almost identically to the correct code — embeddings
   capture DOMAIN/topic, not CORRECTNESS. Vector rank was *worse* than lexical (median 155
   vs 88); fusing pulled lexical slightly down. This is the "domain localizer, NOT bug
   hunter" thesis, confirmed empirically: the funnel finds the right neighborhood; only the
   LLM sniper can judge which line is inverted.
3. **The scenario breaks the localizer's design assumption.** It's built for ONE symptom →
   ONE ~200-line domain. Here 66/359 functions (18% of the codebase) are buggy from a
   generic whole-framework prompt — there is no compact domain to shrink to. Even perfect
   hints wouldn't fix it: the discriminator is the inversion, which no retrieval sees.
   (Random-ranking recall@100 ≈ 18%; the funnel's 50% beats it, so it IS adding signal —
   just not enough to surface all 66 without the sniper reading most of the tree.)

## Right tool for THIS shape

The 100 inversions are uncommitted working-tree changes against Flask's git baseline →
the **DIFF lane** (`canonical_diff.find_bugs_by_diff` vs HEAD) flags all 100 at ~100%
precision because they literally ARE the diff. Cold-lane localization is for *no baseline*
+ a *localized* symptom; scattered corruption with a baseline is the diff lane's job.

## Caveats

Recall numbers are hardware-independent (same model + cosines) → transfer to the machine;
only speed differs (cloud CPU embedded 359 fns in 227s ≈ 0.8s/fn). Vector booster ON via
RRF. If the prompt named specific functions/files, lexical recall would jump — this
measures the *generic-symptom* case.
