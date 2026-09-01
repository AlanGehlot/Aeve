import pytest
from aeve_anchor.markers import MarkerInfo
from aeve_anchor.fuzzy_fallback import score_candidates, resolve_fuzzy

def test_fuzzy_fallback_scoring():
    last_known = "def func_a():\n    return 1"
    
    cand1 = MarkerInfo(1, 2, 3, "function", "func_a_r", "def func_a_r():\n    return 1")
    cand2 = MarkerInfo(5, 6, 7, "function", "func_b", "def func_b():\n    return 2")
    
    scored = score_candidates(last_known, [cand1, cand2])
    assert scored[0][0] == cand1
    assert scored[1][0] == cand2
    
def test_fuzzy_fallback_needs_confirmation():
    last_known = "def func_a():\n    return 1"
    cand1 = MarkerInfo(1, 2, 3, "function", "func_a_r", "def func_a_r():\n    return 1")
    
    res = resolve_fuzzy(last_known, [cand1])
    assert res.status == "needs_confirmation"
    assert res.suggested_match == cand1
    
def test_fuzzy_fallback_no_match():
    res = resolve_fuzzy("def func_a(): pass", [])
    assert res.status == "no_match"
