"""
Regression tests for the second-round memory audit (Tiers 1-3).

No API, no heavy models: the store is real SQLite, and where a runner would need
the embedder/cross-encoder those are stubbed. Each test names the item it pins.
"""
import asyncio
import os
import sqlite3
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from memory.conversation import ConversationStore, KEEP_VERBATIM_TURNS
from memory.sqlite_store import SQLiteStore
from memory.db import connect


def _tmpdb(name="m.db"):
    return os.path.join(tempfile.mkdtemp(prefix="aeve_mem_"), name)


# --------------------------------------------------------------------------- #
# item 4 — _fit must cap an oversized verbatim tail
# --------------------------------------------------------------------------- #

def test_fit_truncates_oversized_tail():
    s = ConversationStore(_tmpdb())
    s.append("c", "user", "hi")
    s.append("c", "assistant", "X" * 400_000)      # one pasted 400KB file
    s.append("c", "user", "now what")
    msgs = s.load("c", max_tokens=12_000)
    total = sum(len(m["content"]) for m in msgs) // 4
    assert total <= 12_000, "returned history exceeds its budget"
    assert len(msgs) == 3, "turns must be truncated, never dropped"


def test_fit_note_is_stable_across_turns():
    # the elision marker must not carry a per-turn count (item 20: prefix cache)
    assert "{" not in ConversationStore._ELISION_NOTE
    assert "message(s)" not in ConversationStore._ELISION_NOTE


# --------------------------------------------------------------------------- #
# item 19 — append seq is unique + ordered even under a tight loop
# --------------------------------------------------------------------------- #

def test_append_seq_unique_and_ordered():
    db = _tmpdb()
    s = ConversationStore(db)
    for i in range(30):
        s.append("c", "user", f"m{i}")
    seqs = [r[0] for r in connect(db).execute(
        "SELECT seq FROM conversation_turns WHERE conversation_id='c' ORDER BY seq")]
    assert seqs == sorted(seqs)
    assert len(seqs) == len(set(seqs))


def test_conversation_uses_wal():
    db = _tmpdb()
    ConversationStore(db)
    mode = connect(db).execute("PRAGMA journal_mode").fetchone()[0]
    assert mode.lower() == "wal"


# --------------------------------------------------------------------------- #
# item 6 — embeddings are tagged with their model; a swap re-encodes
# --------------------------------------------------------------------------- #

def test_embedding_model_is_stored_and_returned():
    s = SQLiteStore(filepath=_tmpdb())
    eid = s.add_entry("did a thing", ["t"], "body",
                      embeddings=[0.1, 0.2, 0.3], embedding_model="modelA")
    row = s.get_all_summaries_and_tags()[eid]
    assert row["embedding_model"] == "modelA"


def test_index_data_reencodes_on_model_mismatch(monkeypatch):
    pytest.importorskip("faiss", reason="optional [memory] extra not installed")
    from memory.vector_search import VectorSearcher
    vs = VectorSearcher(model_name="modelB")
    encoded = {}

    def fake_encode(texts):
        encoded["n"] = len(texts)
        import array
        return [array.array("f", [0.0, 1.0]) for _ in texts]
    monkeypatch.setattr(vs, "encode", fake_encode)
    # stored vector was made by modelA; current model is modelB -> must re-encode
    vs.index_data({1: {"summary": "s", "tags": [], "raw_content": "r",
                       "embeddings": [0.5, 0.5], "embedding_model": "modelA"}})
    assert encoded.get("n") == 1, "foreign-model embedding must be re-encoded"


# --------------------------------------------------------------------------- #
# item 10 — an all-stopword query abstains instead of ORing the corpus
# --------------------------------------------------------------------------- #

def test_fts_tokens_abstains_on_all_stopwords():
    s = SQLiteStore(filepath=_tmpdb())
    assert s._fts_tokens("what did we do again") == []
    assert "crlf" in s._fts_tokens("fix the crlf bug")


# --------------------------------------------------------------------------- #
# item 7 — recency reorders toward newer WITHOUT inverting on negative scores
# --------------------------------------------------------------------------- #

def test_recency_does_not_invert_on_negative_scores():
    from memory.pipeline import MemoryPipeline
    from config import ModelConfig
    s = SQLiteStore(filepath=_tmpdb())
    cfg = ModelConfig(); cfg.memory_retrieval = "vector"
    pipe = MemoryPipeline(s, config=cfg, index_path=None)
    pipe.recency_weight = 0.25
    pipe.store.scope_of = lambda ids: {
        1: {"created_at": 1000.0, "project_id": None, "conversation_id": None},
        2: {"created_at": 1.0, "project_id": None, "conversation_id": None}}
    # 1 = newest and (slightly) most relevant, 2 = older and less relevant,
    # both NEGATIVE (the normal ms-marco regime)
    out = pipe._apply_recency([(1, -3.0), (2, -3.1)])
    assert out[0][0] == 1, "newest+most-relevant must not be demoted"
    # original scores preserved for decide()'s thresholds
    assert dict(out)[1] == -3.0


def test_index_path_none_disables_persistence():
    from memory.pipeline import MemoryPipeline
    from config import ModelConfig
    s = SQLiteStore(filepath=_tmpdb())
    pipe = MemoryPipeline(s, config=ModelConfig(), index_path=None)
    assert pipe.index_path is None
    # and NOT providing it derives a path
    pipe2 = MemoryPipeline(s, config=ModelConfig())
    assert pipe2.index_path and pipe2.index_path.endswith(".faiss")
