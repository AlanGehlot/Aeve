"""
Memory package.

`MemoryPipeline` is exported lazily. Importing it eagerly pulled litellm,
faiss and sentence-transformers into the process for anything that touched
`memory.*` at all - including `memory.logger`, which is imported by modules
that have no interest in retrieval. That turned a one-line logging import into
several seconds of model-library startup, and made `memory` unimportable
wherever those heavy deps were missing.
"""
from .sqlite_store import SQLiteStore
from .conversation import ConversationStore

__all__ = ["SQLiteStore", "ConversationStore", "MemoryPipeline"]


def __getattr__(name):
    if name == "MemoryPipeline":
        from .pipeline import MemoryPipeline
        return MemoryPipeline
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
