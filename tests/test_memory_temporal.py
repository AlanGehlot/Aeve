"""
Fix #2 — temporal / ordinal routing in the selector (memory/select.py).

The selector never saw WHEN anything happened, so "the first bug we fixed", "the
most recent change", "the thing we did before" had no lexical hook and no notion
of order. Every memory carries `created_at`; this surfaces it — a date on every
block, plus, for a temporal/ordinal query, an explicit oldest→newest ordering of
the candidate ids (the "number in front of it" handle).

No API calls: litellm.acompletion is stubbed.
"""
import asyncio
import os
import re
import sys
import tempfile
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import litellm  # noqa: E402
from memory.select import (  # noqa: E402
    select_memories, _is_temporal, _fmt_date, _chronology_line, _block)
from memory.sqlite_store import SQLiteStore  # noqa: E402


# --------------------------------------------------------------------------- #
# helpers (mirror test_memory_select.py)
# --------------------------------------------------------------------------- #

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
    """ids inserted OUT of time order, so id-order != chronological order:
        id 1 -> newest (t=3000), id 2 -> oldest (t=1000), id 3 -> middle (2000)."""
    path = os.path.join(tempfile.mkdtemp(prefix="aeve_temporal_"), "m.db")
    s = SQLiteStore(filepath=path)
    s.add_entry("Fixed the reranker confidence bug.", ["rerank"], "raw a",
                project_id="p1", conversation_id="c1", created_at=3000.0)
    s.add_entry("Fixed the very first bug: CRLF conversion.", ["crlf"], "raw b",
                project_id="p1", conversation_id="c1", created_at=1000.0)
    s.add_entry("Added WAL to the database.", ["wal"], "raw c",
                project_id="p1", conversation_id="c1", created_at=2000.0)
    yield s
    litellm.acompletion = None


# --------------------------------------------------------------------------- #
# unit: the detector and the renderers
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("q", [
    "what was the first thing we did",
    "the earliest bug we fixed",
    "the most recent change",
    "the latest fix",
    "what did we do before this",
    "the previous approach",
    "did we do this earlier",
    "the original design",
    "what happened yesterday",
])
def test_is_temporal_detects_order_and_time_words(q):
    assert _is_temporal(q)


@pytest.mark.parametrize("q", [
    "fix the crlf bug in the patch tool",
    "add a WAL mode to sqlite",
    "why is retrieval returning nothing",
])
def test_is_temporal_ignores_plain_requests(q):
    assert not _is_temporal(q)


def test_block_carries_a_date():
    line = _block({"id": 7, "summary": "did a thing", "tags": ["t"],
                   "created_at": 1000.0})
    assert re.search(r"^7 \[\d{4}-\d{2}-\d{2} \d{2}:\d{2}\]: did a thing", line)


def test_fmt_date_is_robust_to_garbage():
    assert _fmt_date(None) == "undated"
    assert _fmt_date("not-a-number") == "undated"
    assert re.match(r"\d{4}-\d{2}-\d{2}", _fmt_date(1000.0))


def test_chronology_line_orders_oldest_to_newest():
    cands = [{"id": 1, "created_at": 3000.0},
             {"id": 2, "created_at": 1000.0},
             {"id": 3, "created_at": 2000.0}]
    line = _chronology_line(cands)
    assert "2, 3, 1" in line          # oldest(2) -> middle(3) -> newest(1)


def test_chronology_line_empty_when_too_few_dated():
    assert _chronology_line([{"id": 1, "created_at": 1.0}]) == ""
    assert _chronology_line([{"id": 1}, {"id": 2}]) == ""    # undated


# --------------------------------------------------------------------------- #
# end to end: prompt content on temporal vs plain queries
# --------------------------------------------------------------------------- #

def test_temporal_query_injects_chronology(store):
    captured = []
    stub_model("[2]", capture=captured)
    ids = run(select_memories(store, "what was the FIRST bug we fixed",
                              top_k=5, project_id="p1", model="stub/flash"))
    assert ids == [2]
    prompt = captured[0]
    assert "ORDER (oldest first, newest last): 2, 3, 1" in prompt


def test_plain_query_has_dates_but_no_chronology(store):
    captured = []
    stub_model("[1]", capture=captured)
    run(select_memories(store, "fix the reranker confidence bug",
                        top_k=5, project_id="p1", model="stub/flash"))
    prompt = captured[0]
    assert "ORDER (oldest first" not in prompt        # not a temporal query
    # but every block still carries a date the model could use
    assert re.search(r"\d+ \[\d{4}-\d{2}-\d{2} \d{2}:\d{2}\]:", prompt)


def test_selector_can_pick_the_most_recent(store):
    # the model is handed the ordering; here it returns the newest id (1)
    stub_model("[1]")
    ids = run(select_memories(store, "what was the most recent thing we did",
                              top_k=1, project_id="p1", model="stub/flash"))
    assert ids == [1]
