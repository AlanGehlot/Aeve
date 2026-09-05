"""
aeve_flow — deterministic graph-localized bug detection + gated fixing.

A standalone package (kept separate from Aeve's core on purpose): it rides
tree-sitter, overlays a big-model intent onto a code graph to LOCALIZE
structural/value divergences, applies DETERMINISTIC span-precise fixes gated so
they can never corrupt a file, and — crucially — FALLS BACK to the normal agent
on anything it can't handle. It only ever speeds a task up; it never gates one.

Public API
----------
Graph:      build_cpg_ts(src, lang), build_graph_safe(src, lang), supported_languages()
            build_cpg(src)  (Python, stdlib-ast), outline(block)
Intent:     load_intent(dict|json|path)
Overlap:    overlap(intent, graph.flatten()) -> Report(findings, divergences)
Fix:        corrected_text_for(finding, node), safe_apply / safe_apply_c / safe_insert
Extend:     propose_and_commit(lang, concept, node_type, example)   (validated)
Seam:       try_localize_and_fix(source, lang, intent)  -> result | None(fallback)

The `try_localize_and_fix` seam is what Aeve calls; a `None` return means
"fall back to the normal agent."
"""
from .canon import Construct
from .cpg import Block, build_cpg, outline
from .cpg_ts import (build_cpg_ts, build_graph_safe, supported_languages,
                     reload_map)
from .intent import Intent, Expectation, load_intent
from .overlap import (overlap, Report, Finding,
                      OK, VALUE_DIVERGENCE, MISSING, UNCHECKABLE)
from .safe_edit import (SafeEditResult, safe_apply, safe_apply_ts, safe_insert,
                        corrected_text_for)
from .extend_map import propose_and_commit, validate, ExtendResult
from .adapter import try_localize_and_fix, FlowResult

__version__ = "0.1.0"

__all__ = [
    "Construct", "Block", "build_cpg", "outline",
    "build_cpg_ts", "build_graph_safe", "supported_languages", "reload_map",
    "Intent", "Expectation", "load_intent",
    "overlap", "Report", "Finding", "OK", "VALUE_DIVERGENCE", "MISSING", "UNCHECKABLE",
    "SafeEditResult", "safe_apply", "safe_apply_ts", "safe_insert", "corrected_text_for",
    "propose_and_commit", "validate", "ExtendResult",
    "try_localize_and_fix", "FlowResult", "__version__",
]
