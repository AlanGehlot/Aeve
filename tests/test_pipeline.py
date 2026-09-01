import pytest
import os
from memory.sqlite_store import SQLiteStore
from memory.pipeline import MemoryPipeline

# This suite exercises the DENSE path (add_turn embeds every entry), which
# needs the optional [memory] extra. Without it the app runs keyword-only by
# design, so absence is an environment, not a failure.
pytest.importorskip("sentence_transformers",
                    reason="optional [memory] extra not installed")
pytest.importorskip("faiss", reason="optional [memory] extra not installed")

@pytest.fixture
def memory_pipeline(tmp_path):
    store_path = os.path.join(tmp_path, "test_store.json")
    store = SQLiteStore(filepath=store_path)
    pipeline = MemoryPipeline(store)
    return pipeline

def test_add_and_retrieve_exact_match(memory_pipeline):
    # Add an entry with a specific error code
    memory_pipeline.add_turn(
        summary="User reported a database connection error.",
        tags=["database", "PostgreSQL", "ERR_502", "connection"],
        raw_content="def connect_db():\n    raise ConnectionError('ERR_502')"
    )
    
    # Query for the specific error code
    # This should trigger BM25 and return the exact match immediately
    context = memory_pipeline.get_context(query="What does ERR_502 mean?", top_k=1)
    
    assert "ERR_502" in context
    assert "def connect_db" in context


