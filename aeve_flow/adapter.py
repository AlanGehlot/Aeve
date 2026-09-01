"""
The Aeve integration seam — ONE call, fallback-aware, never raises.

Aeve hands this a dictionary of {filepath: source_code} + a big-model intent.
It returns a FlowResult with any deterministic value-fixes already applied (and
validated), plus the findings that need a runtime oracle or the normal agent.
It returns `None` (or FlowResult.fell_back=True) whenever the graph cannot be
trusted for any input file — unsupported language, parse too broken, nothing
extractable — so Aeve keeps its normal path for those. The graph is an
accelerator, not a gate.

Aeve usage
----------
    from aeve_flow import try_localize_and_fix
    res = try_localize_and_fix({"src/main.py": source}, intent_dict)
    if res is None or res.fell_back:
        ... run the normal agent ...
    else:
        new_sources = res.fixed_sources    # dict of modified files
        needs_runtime = res.needs_runtime  # value/logic the graph could not settle
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from .cpg import build_cpg
from .cpg_ts import build_graph_safe
from .intent import Expectation, load_intent
from .overlap import overlap, VALUE_DIVERGENCE, MISSING, UNCHECKABLE, Report
from .safe_edit import corrected_text_for, safe_apply, safe_apply_ts, safe_insert


@dataclass
class FlowResult:
    fell_back: bool
    reason: str
    fixed_sources: Dict[str, str] = field(default_factory=dict)
    applied: List[Dict[str, Any]] = field(default_factory=list)   # {id, path, before, after, file}
    missing: List[Dict[str, Any]] = field(default_factory=list)   # structural gaps -> generate
    needs_runtime: List[Dict[str, Any]] = field(default_factory=list)  # value/logic -> test/sanitizer
    coverage: Dict[str, Any] = field(default_factory=dict)
    
    # Backward compatibility for single-file tests
    @property
    def fixed_source(self) -> str:
        if len(self.fixed_sources) == 1:
            return list(self.fixed_sources.values())[0]
        return ""


def _graph_for(source: str, lang: str):
    """Python uses the exact stdlib-ast frontend; everything else the generic
    tree-sitter one with its fallback signal."""
    if lang == "python":
        try:
            return build_cpg(source), True, "ok", {}
        except SyntaxError as e:
            return None, False, f"python parse error: {e}", {}
    return build_graph_safe(source, lang)


def try_localize_and_fix(sources: "Dict[str, str] | str", 
                         intent: "dict | str",
                         lang: Optional[str] = None,
                         generate_fn: Optional[Callable[[Dict[str, Any], str], Optional[Tuple[str, str]]]] = None) -> Optional[FlowResult]:
    """Localize divergences and apply deterministic value-fixes, gated.
    `sources` can be a single source string or a dict of {filepath: source}.
    `lang` is optional if it's provided inside `intent`.
    `generate_fn` is an optional callback `(missing_task) -> generated_source` used to satisfy MISSING constructs.
    Returns a FlowResult, or None to signal fallback. Never raises."""
    try:
        loaded_intent = load_intent(intent)
        lang = lang or loaded_intent.language
        
        # Normalize to dict
        if isinstance(sources, str):
            # For backward compatibility, pretend it's a single unnamed file
            sources_dict = {"": sources}
        else:
            sources_dict = sources
            
        result = FlowResult(False, "ok", fixed_sources=sources_dict.copy())
        
        # We group expectations by the file they target to process files in isolation
        exps_by_file = {}
        for exp in loaded_intent.expectations:
            # If no file is specified in match, and we only have 1 file, assume it's that file
            target_file = exp.match.get("file", "")
            if target_file not in sources_dict and len(sources_dict) == 1:
                target_file = list(sources_dict.keys())[0]
            exps_by_file.setdefault(target_file, []).append(exp)

        # Process each file (Edit Session loop)
        for filepath, source in sources_dict.items():
            file_exps = exps_by_file.get(filepath, [])
            if not file_exps:
                continue

            current_source = source
            
            # We process expectations sequentially. If we apply a structural/value edit, 
            # we MUST re-parse to avoid stale spans for the next expectations.
            for exp in file_exps:
                # 1. Parse current state of the file
                graph, ok, reason, cov = _graph_for(current_source, lang)
                if not ok or graph is None:
                    return FlowResult(True, f"file {filepath} not trustworthy: {reason}", coverage=cov or {})
                if not result.coverage:
                    result.coverage = cov or {}

                # 2. Check this single expectation
                # We mock a 1-expectation intent for overlap
                single_intent = load_intent({"requirement": loaded_intent.requirement, 
                                             "language": loaded_intent.language, 
                                             "expectations": [{"id": exp.id, "kind": exp.kind, "match": exp.match, "expect": exp.expect, "severity": exp.severity, "note": exp.note}]})
                report = overlap(single_intent, graph.flatten())
                if not report.findings:
                    continue
                    
                f = report.findings[0]
                
                # 3. Apply fixes if divergent
                if f.verdict == VALUE_DIVERGENCE:
                    node = graph.find_by_path(f.path)
                    new_text = corrected_text_for(f, node) if node is not None else None
                    if node is not None and new_text is not None:
                        if lang == "python":
                            res = safe_apply(current_source, node, new_text)
                        else:
                            res = safe_apply_ts(current_source, node, new_text, lang)
                            
                        if res.applied:
                            current_source = res.new_source
                            result.fixed_sources[filepath] = current_source
                            result.applied.append({"id": f.expectation_id, "path": f.path,
                                                   "before": f.actual, "after": f.expected, "file": filepath})
                            continue
                    # located but not deterministically fixable -> hand off
                    result.needs_runtime.append({"id": f.expectation_id, "path": f.path,
                                                 "note": "value divergence not auto-fixable", "file": filepath})
                                                 
                elif f.verdict == MISSING:
                    # Generate Missing Code Loop
                    task_dict = {"id": f.expectation_id, "note": f.note, "file": filepath, "kind": exp.kind, "match": exp.match, "expect": exp.expect}
                    if generate_fn is not None:
                        # generate_fn should return (new_code, anchor_path)
                        gen_res = generate_fn(task_dict, current_source)
                        if gen_res:
                            new_code, anchor_path = gen_res
                            anchor_node = graph.find_by_path(anchor_path)
                            if anchor_node is not None and new_code:
                                res = safe_insert(current_source, anchor_node, new_code)
                                if res.applied:
                                    current_source = res.new_source
                                    result.fixed_sources[filepath] = current_source
                                    task_dict["inserted"] = new_code
                                    task_dict["anchor"] = anchor_path
                    
                    result.missing.append(task_dict)
                    
                elif f.verdict == UNCHECKABLE:
                    result.needs_runtime.append({"id": f.expectation_id, "note": f.note, "file": filepath})

        return result
    except Exception as e:
        import traceback
        return FlowResult(True, f"aeve_flow error, falling back: {e}\n{traceback.format_exc()}")
