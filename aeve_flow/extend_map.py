"""
The extend-tool: grow lang_map.json from real misses — but only with mappings
that are VALIDATED first, so a hallucinated entry can't poison extraction.

The rule (same fail-safe discipline as safe_edit): a proposed mapping is
committed ONLY if, on the example that triggered it, adding the mapping makes the
extractor recognize something it didn't before. If it changes nothing (or
errors), it is refused. An unvalidated mapping never touches the file.

The big model calls `propose_and_commit(lang, concept, node_type, example,
expect_kind)` when the graph missed a construct it had to handle by fallback;
the tool proves the mapping works, then appends it.
"""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from typing import Tuple

from . import cpg_ts

_CONCEPTS = {"function", "if", "loop", "compare", "call", "return", "assign"}
_KIND_FOR = {"function": "function", "if": "branch", "loop": "compare",
             "compare": "compare", "call": "call", "return": "return", "assign": "assign"}


@dataclass
class ExtendResult:
    committed: bool
    valid: bool
    reason: str
    before: int = 0
    after: int = 0


def _count(graph, expect_kind: str) -> int:
    if graph is None:
        return 0
    if expect_kind == "function":
        return len(graph.walk()) - 1          # scopes minus the module root
    return sum(1 for n in graph.flatten() if n.kind == expect_kind)


def validate(lang: str, concept: str, node_type: str, example: str,
             expect_kind: str = None) -> Tuple[bool, int, int, str]:
    """Does adding `node_type` to `lang`.`concept` make the extractor recognize
    a new construct on `example`? Returns (ok, before, after, detail)."""
    if concept not in _CONCEPTS:
        return False, 0, 0, f"unknown concept {concept!r}"
    expect_kind = expect_kind or _KIND_FOR[concept]
    
    try:
        g0, _, _, _ = cpg_ts.build_graph_safe(example, lang)
        before = _count(g0, expect_kind)
        
        cfg = copy.deepcopy(cpg_ts._cfg(lang) or {})
        lst = cfg.setdefault(concept, [])
        if node_type in lst:
            return False, before, before, f"{node_type!r} already mapped for {lang}.{concept}"
        lst.append(node_type)
        
        g1, _, _, _ = cpg_ts.build_graph_safe(example, lang, override_cfg=cfg)
        after = _count(g1, expect_kind)
    except Exception as e:
        return False, 0, 0, f"validation error: {e}"

    if after > before:
        return True, before, after, f"mapping recognized {after - before} new {expect_kind}(s)"
    return False, before, after, "mapping changed nothing on the example - refused"


def propose_and_commit(lang: str, concept: str, node_type: str, example: str,
                       expect_kind: str = None) -> ExtendResult:
    ok, before, after, detail = validate(lang, concept, node_type, example, expect_kind)
    if not ok:
        return ExtendResult(False, False, detail, before, after)
    
    with open(cpg_ts._MAP_PATH, encoding="utf-8") as f:
        disk = json.load(f)
    disk.setdefault("languages", {}).setdefault(lang, {}).setdefault(concept, [])
    if node_type not in disk["languages"][lang][concept]:
        disk["languages"][lang][concept].append(node_type)
        
    with open(cpg_ts._MAP_PATH, "w", encoding="utf-8") as f:
        json.dump(disk, f, indent=2)
        
    # the lru_cache in cpg_ts automatically busts because the file mtime changes
    return ExtendResult(True, True, f"committed: {lang}.{concept} += {node_type!r} ({detail})",
                        before, after)
