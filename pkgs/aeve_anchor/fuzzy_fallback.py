from typing import Literal, List, Optional
from dataclasses import dataclass
from difflib import SequenceMatcher

from aeve_anchor.markers import MarkerInfo

@dataclass
class FuzzyResult:
    status: Literal["needs_confirmation", "no_match"]
    suggested_match: Optional[MarkerInfo] = None
    score: float = 0.0
    alternatives: Optional[List[MarkerInfo]] = None

def score_candidates(
    last_known_content: str,
    candidates: List[MarkerInfo],
) -> List[tuple[MarkerInfo, float]]:
    scored = []
    for cand in candidates:
        ratio = SequenceMatcher(None, last_known_content, cand.content_snapshot).ratio()
        scored.append((cand, ratio))
    scored.sort(key=lambda x: x[1], reverse=True)
    return scored

def resolve_fuzzy(last_known_content: str, candidates: List[MarkerInfo]) -> FuzzyResult:
    scored = score_candidates(last_known_content, candidates)
    if not scored:
        return FuzzyResult(status="no_match", alternatives=[])
        
    top_cand, top_score = scored[0]
    alts = [c for c, s in scored[1:4]]
    
    threshold = 0.90 if len(last_known_content) < 100 else 0.70
    if top_score < threshold:
        return FuzzyResult(status="no_match", alternatives=alts)
        
    # Collision Guard: If the second best candidate is nearly identical in score, it's ambiguous
    if len(scored) > 1:
        runner_up_score = scored[1][1]
        if (top_score - runner_up_score) < 0.05:
            return FuzzyResult(status="no_match", alternatives=alts)
    
    return FuzzyResult(
        status="needs_confirmation",
        suggested_match=top_cand,
        score=top_score,
        alternatives=alts,
    )
