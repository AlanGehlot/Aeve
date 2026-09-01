"""
Regression tests for the stage-2 gate.

bench_memory_eval.py measured stage 1 reaching 100% recall@20 and the shipped
stage 1+2 result collapsing to 43% — 20% on vague and paraphrased queries.
The cause was not the ranking; it was Reranker.decide returning
`confident=True` alongside an EMPTY selection whenever no candidate cleared the
relevance floor, which suppressed the LLM selector exactly when stage 2 had
failed to find anything.

These tests pin the contract that makes that unrecoverable state impossible:
an empty stage-2 result must always be an escalation.

No models and no API: the cross-encoder is replaced with a stub that returns
whatever scores the test wants.
"""
import asyncio
import os
import sys
import tempfile
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from memory.reranker import Reranker, DEFAULT_CONFIDENT, DEFAULT_MARGIN  # noqa
from memory.sqlite_store import SQLiteStore  # noqa
from config import ModelConfig  # noqa


# --------------------------------------------------------------------------- #
# decide()
# --------------------------------------------------------------------------- #

def test_nothing_clears_the_floor_escalates_instead_of_deciding():
    """The regression. All-negative logits is the normal shape for a relevant
    document phrased differently, not proof of irrelevance."""
    reranked = [(1, -0.4), (2, -2.1), (3, -6.0)]
    selected, confident, reason = Reranker.decide(reranked, top_k=5, floor=0.0)
    assert selected == []
    assert confident is False, "empty stage-2 result must escalate to stage 3"
    assert "floor" in reason


def test_clear_winner_is_still_decided_without_escalating():
    reranked = [(1, 8.0), (2, -1.0), (3, -4.0)]
    selected, confident, reason = Reranker.decide(
        reranked, top_k=5, floor=0.0, confident=DEFAULT_CONFIDENT,
        margin=DEFAULT_MARGIN)
    assert selected == [1] and confident is True


def test_weak_top_score_escalates():
    reranked = [(1, 1.0), (2, 0.9)]
    selected, confident, _ = Reranker.decide(reranked, top_k=5, floor=0.0,
                                             confident=2.0, margin=1.0)
    assert selected == [1, 2] and confident is False


def test_narrow_gap_escalates():
    reranked = [(1, 5.0), (2, 4.8), (3, 4.7)]
    selected, confident, _ = Reranker.decide(reranked, top_k=1, floor=0.0,
                                             confident=2.0, margin=1.0)
    assert selected == [1] and confident is False


def test_no_scores_at_all_escalates():
    selected, confident, _ = Reranker.decide([], top_k=5)
    assert selected == [] and confident is False


# --------------------------------------------------------------------------- #
# pipeline.search / get_context must consult stage 3 on an empty stage 2
# --------------------------------------------------------------------------- #

class _StubReranker:
    """Scores everything negative — the measured failure shape."""
    def rerank(self, query, candidates, entries):
        return [(cid, -1.0 - i) for i, (cid, _) in enumerate(candidates)]

    @staticmethod
    def build_doc(d):
        return ""


@pytest.fixture
def pipe():
    from memory.pipeline import MemoryPipeline
    path = os.path.join(tempfile.mkdtemp(prefix="aeve_gate_"), "m.db")
    store = SQLiteStore(filepath=path)
    for i in range(4):
        store.add_entry(f"Memory number {i}.", ["t"], f"body {i}",
                        project_id="p1")
    cfg = ModelConfig()
    cfg.memory_retrieval = "vector"          # exercise the legacy funnel
    p = MemoryPipeline(store, config=cfg, index_path=None)
    p.reranker = _StubReranker()
    p._needs_reindex = False                 # never build a real FAISS index
    p.vector_search.index = object()
    # stage 1 is not under test: hand back a fixed candidate set
    async def _recall(query, top_k, project_id=None, exclude_conversation_id=None,
                      exclude_conversation_after=None):
        return [(1, 0.9), (2, 0.8), (3, 0.7), (4, 0.6)]
    p._recall = _recall
    return p


def test_search_escalates_to_selector_when_stage2_keeps_nothing(pipe):
    asked = {}

    async def _sel(query, candidate_ids, top_k, budget=None):
        asked["ids"] = list(candidate_ids)
        return [3]
    pipe._llm_select = _sel

    got = asyncio.run(pipe.search("vague phrasing", top_k=5, project_id="p1"))
    assert asked, "stage 3 was never consulted — the regression is back"
    assert got == [3]


def test_get_context_escalates_when_stage2_keeps_nothing(pipe):
    async def _sel(query, candidate_ids, top_k, budget=None):
        return [2]
    pipe._llm_select = _sel

    ctx = asyncio.run(pipe.get_context("vague phrasing", top_k=5,
                                       project_id="p1"))
    assert "Memory number 1" in ctx      # entry id 2 is "Memory number 1"


def test_selector_declining_still_yields_empty(pipe):
    """Escalating must not invent context when the selector says nothing fits."""
    async def _sel(query, candidate_ids, top_k, budget=None):
        return []
    pipe._llm_select = _sel
    assert asyncio.run(pipe.get_context("vague", top_k=5, project_id="p1")) == ""


def test_selector_unavailable_falls_back_to_ranking(pipe):
    """
    If stage 3 cannot answer, use the ranking rather than nothing.

    With the reranker off (the default) that ranking is stage 1's fused order,
    so a provider outage degrades to plain hybrid retrieval instead of wiping
    memory for the turn.
    """
    async def _sel(query, candidate_ids, top_k, budget=None):
        return None                      # what _llm_select returns on failure
    pipe._llm_select = _sel
    got = asyncio.run(pipe.search("vague", top_k=5, project_id="p1"))
    assert got == [1, 2, 3, 4]


def test_selector_unavailable_with_rerank_on_falls_back_to_ranking(pipe):
    """
    Cross-encoder on, every score under the floor, selector unavailable: the
    fix (item 9) is to keep the best ranking rather than return nothing. A
    provider outage must not silently blank out memory that stage 1 found.
    """
    pipe.use_rerank = True
    pipe.reranker = _StubReranker()      # all-negative scores, ranked order preserved

    async def _sel(query, candidate_ids, top_k, budget=None):
        return None                      # selector unavailable
    pipe._llm_select = _sel
    got = asyncio.run(pipe.search("vague", top_k=5, project_id="p1"))
    assert got, "a provider outage must not blank out stage-1 results"
    assert set(got) <= {1, 2, 3, 4}


# --------------------------------------------------------------------------- #
# Cross-encoder disabled by default (measured: no ranking gain, -6pp recall,
# ~145x latency). Stage 1's order must reach the selector untouched.
# --------------------------------------------------------------------------- #

class _ExplodingReranker:
    """Fails loudly if stage 2 runs when it is supposed to be off."""
    def rerank(self, *a, **kw):
        raise AssertionError("cross-encoder ran while memory_rerank=False")

    @staticmethod
    def build_doc(d):
        return ""


def test_rerank_is_off_by_default():
    assert ModelConfig().memory_rerank is False


def test_reranker_never_runs_when_disabled(pipe):
    pipe.use_rerank = False
    pipe.reranker = _ExplodingReranker()
    seen = {}

    async def _sel(query, candidate_ids, top_k, budget=None):
        seen["ids"] = list(candidate_ids)
        return [4]
    pipe._llm_select = _sel

    got = asyncio.run(pipe.search("anything", top_k=5, project_id="p1"))
    assert got == [4]
    # stage 1's fused order arrived intact, best-first
    assert seen["ids"][:4] == [1, 2, 3, 4]


def test_disabled_reranker_still_lets_selector_decline(pipe):
    pipe.use_rerank = False
    pipe.reranker = _ExplodingReranker()

    async def _sel(query, candidate_ids, top_k, budget=None):
        return []
    pipe._llm_select = _sel
    assert asyncio.run(pipe.get_context("anything", top_k=5,
                                        project_id="p1")) == ""


def test_enabling_rerank_restores_the_cross_encoder_path(pipe):
    """The stage is off, not deleted — vector mode with rerank=True still works."""
    pipe.use_rerank = True
    pipe.reranker = _StubReranker()          # scores everything negative
    called = {}

    async def _sel(query, candidate_ids, top_k, budget=None):
        called["yes"] = True
        return [2]
    pipe._llm_select = _sel
    got = asyncio.run(pipe.search("vague", top_k=5, project_id="p1"))
    assert called and got == [2]
