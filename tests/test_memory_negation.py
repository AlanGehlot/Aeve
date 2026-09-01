"""
Negation / exclusion handling in the selector (memory/select.py).

The problem (see the negation demo): retrieval reads "not the reranker one" as
"about the reranker" — "not" is a stopword, dropped before search, and the
excluded term is the highest-signal word, so keyword/dense rank the EXCLUDED
memory first. The selector can reason about "not", but a cheap model is
unreliable at it, so there is a deterministic backstop that pulls the excluded
term out and drops matching picks — on both the model path and the FTS fallback.

No API calls: litellm.acompletion is stubbed.
"""
import asyncio
import os
import sys
import tempfile
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import litellm  # noqa: E402
from memory.select import (  # noqa: E402
    select_memories, _negation_terms, _drop_negated, _SELECT_PROMPT)
from memory.sqlite_store import SQLiteStore  # noqa: E402


class _Resp:
    def __init__(self, content):
        self.choices = [types.SimpleNamespace(
            message=types.SimpleNamespace(content=content))]
        self.usage = {"prompt_tokens": 200, "completion_tokens": 4}


def stub_model(reply, capture=None):
    async def _fake(model=None, messages=None, **kw):
        if capture is not None:
            capture.append(messages[0]["content"])
        return _Resp(reply)
    litellm.acompletion = _fake


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def store():
    """id 1 = the reranker memory (the one users negate); 2,3 = the alternatives."""
    path = os.path.join(tempfile.mkdtemp(prefix="aeve_neg_"), "m.db")
    s = SQLiteStore(filepath=path)
    s.add_entry("Fixed the reranker confidence bug that destroyed recall.",
                ["reranker", "memory"], "raw1", project_id="p1",
                conversation_id="cA", created_at=3000.0)
    s.add_entry("Fixed the memory exclusion bug: same-conversation-old gap.",
                ["memory", "exclusion"], "raw2", project_id="p1",
                conversation_id="cB", created_at=2000.0)
    s.add_entry("Added temporal ordering to the memory selector.",
                ["memory", "temporal"], "raw3", project_id="p1",
                conversation_id="cC", created_at=1000.0)
    yield s
    litellm.acompletion = None


# --------------------------------------------------------------------------- #
# term extraction
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("query,expected", [
    ("not the reranker one, the other memory fix", ["reranker"]),
    ("not the reranker",                            ["reranker"]),
    ("other than the CRLF fix",                     ["crlf"]),
    ("excluding the security patch",                ["security", "patch"]),
    ("without the reranker change",                 ["reranker"]),
    ("the memory fix, not the reranker one",        ["reranker"]),
])
def test_negation_terms_extracts_the_excluded_thing(query, expected):
    assert _negation_terms(query) == expected


@pytest.mark.parametrize("query", [
    "fix the reranker bug",                 # no negation at all
    "why is retrieval not working",         # 'not working' — no determiner
    "the parser does not run",              # 'not run' — no determiner
    "make sure it does not crash",          # 'not crash'
    "redo what we did",                     # plain
])
def test_negation_terms_ignores_non_exclusions(query):
    assert _negation_terms(query) == []


def test_drop_negated_removes_matches_but_never_blanks():
    by_id = {1: {"summary": "reranker fix", "tags": ["reranker"]},
             2: {"summary": "memory exclusion fix", "tags": ["memory"]}}
    assert _drop_negated([1, 2], by_id, ["reranker"]) == [2]
    # every pick matches the excluded term -> keep them all, don't blank
    assert _drop_negated([1], by_id, ["reranker"]) == [1]
    # no terms -> unchanged
    assert _drop_negated([1, 2], by_id, []) == [1, 2]


# --------------------------------------------------------------------------- #
# end to end
# --------------------------------------------------------------------------- #

def test_model_pick_of_negated_memory_is_dropped(store):
    # cheap model ignores the 'not' and returns the reranker memory anyway...
    stub_model("[1, 2, 3]")
    ids = run(select_memories(store, "not the reranker one, the other memory fix",
                              top_k=5, project_id="p1", model="stub/flash"))
    assert ids == [2, 3]            # the excluded reranker (id 1) is filtered out


def test_all_picks_negated_does_not_blank(store):
    stub_model("[1]")              # model returned ONLY the excluded one
    ids = run(select_memories(store, "not the reranker one", top_k=5,
                              project_id="p1", model="stub/flash"))
    assert ids == [1]              # kept, because blanking is worse than a miss


def test_plain_query_is_unaffected(store):
    stub_model("[1]")
    ids = run(select_memories(store, "fix the reranker confidence bug",
                              top_k=5, project_id="p1", model="stub/flash"))
    assert ids == [1]              # no negation -> the reranker memory is fine


def test_degrade_path_also_honours_negation(store):
    # no model configured -> degrade to ranking order, which (full scan) is
    # newest-first [1,2,3]; the excluded reranker must still be dropped
    litellm.acompletion = None
    ids = run(select_memories(store, "not the reranker one, the other memory fix",
                              top_k=5, project_id="p1", model=None))
    assert 1 not in ids
    assert 2 in ids and 3 in ids


def test_prompt_carries_the_exclusion_instruction():
    assert "EXCLUDES" in _SELECT_PROMPT and "not the X" in _SELECT_PROMPT
