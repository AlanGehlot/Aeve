"""
Tests for selector-based memory retrieval (memory/select.py).

No API calls: litellm.acompletion is stubbed. Three grades of stub model are
used deliberately —

  perfect  returns the right id                -> upper bound
  sloppy   fenced JSON, prose, wrong-type ids  -> what a cheap model does
  broken   garbage / raises                    -> must degrade, never crash

because the design's whole premise is that a *weak* model is good enough once
recall is guaranteed. If the parser only survives clean JSON, that premise is
false.
"""
import asyncio
import os
import sys
import tempfile
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import litellm  # noqa: E402
from memory.select import select_memories, _parse_ids  # noqa: E402
from memory.sqlite_store import SQLiteStore  # noqa: E402


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

class _Msg:
    def __init__(self, content):
        self.content = content


class _Resp:
    def __init__(self, content):
        self.choices = [types.SimpleNamespace(message=_Msg(content))]
        self.usage = {"prompt_tokens": 300, "completion_tokens": 8}


def stub_model(reply, capture=None):
    """Replace litellm.acompletion with one that returns `reply`."""
    async def _fake(model=None, messages=None, **kw):
        if capture is not None:
            capture.append(messages[0]["content"])
        if isinstance(reply, Exception):
            raise reply
        return _Resp(reply)
    litellm.acompletion = _fake


@pytest.fixture
def store():
    path = os.path.join(tempfile.mkdtemp(prefix="aeve_sel_"), "m.db")
    s = SQLiteStore(filepath=path)
    s.add_entry("Fixed CRLF conversion in patch_tool's exact match path.",
                ["patch_tool", "crlf"], "raw crlf body", project_id="p1",
                conversation_id="c1")
    s.add_entry("Closed the shell brace grouping bypass in classify_command.",
                ["security", "shell"], "raw security body", project_id="p1",
                conversation_id="c1")
    s.add_entry("Added WAL and a busy timeout to the memory database.",
                ["sqlite", "wal"], "raw wal body", project_id="p1",
                conversation_id="c2")
    s.add_entry("Unrelated work in another project entirely.",
                ["other"], "raw other body", project_id="p2",
                conversation_id="c9")
    yield s
    litellm.acompletion = None      # force any missed stub to fail loudly


def run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------- #
# parser robustness — the premise that a weak model suffices
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("reply,expected", [
    ("[1, 3]",                          [1, 3]),
    ("  [1,3]  ",                       [1, 3]),
    ('```json\n[1, 3]\n```',            [1, 3]),
    ('```\n[3]\n```',                   [3]),
    ('Answer: [3]',                     [3]),
    ('The relevant ids are [1].',       [1]),
    ('["1", "3"]',                      [1, 3]),
    ('[]',                              []),
    ('[99]',                            []),          # hallucinated id dropped
    ('[1, 99, 3]',                      [1, 3]),      # partial hallucination
    ('3',                               [3]),         # bare integer
])
def test_parse_ids_tolerates_cheap_model_output(reply, expected):
    assert _parse_ids(reply, valid={1, 2, 3, 4}, top_k=5) == expected


def test_parse_ids_returns_none_when_unusable():
    assert _parse_ids("", valid={1}, top_k=5) is None
    assert _parse_ids("I could not determine which memories are relevant "
                      "because the request is ambiguous and I need more "
                      "information about what you mean by that.",
                      valid={1}, top_k=5) is None


def test_parse_ids_respects_top_k():
    assert _parse_ids("[1,2,3,4]", valid={1, 2, 3, 4}, top_k=2) == [1, 2]


# --------------------------------------------------------------------------- #
# selection behaviour
# --------------------------------------------------------------------------- #

def test_selects_what_the_model_picks(store):
    stub_model("[2]")
    ids = run(select_memories(store, "the rm -rf security thing",
                              top_k=5, project_id="p1", model="stub/flash"))
    assert ids == [2]


def test_small_corpus_sends_every_summary_no_prefilter(store):
    """The core claim: below full_scan_max nothing can be missed, because the
    model is shown everything in scope — even with a query that shares no
    words with the target."""
    captured = []
    stub_model("[1]", capture=captured)
    ids = run(select_memories(store, "zzzz nonsense query with no overlap",
                              top_k=5, project_id="p1", model="stub/flash"))
    assert ids == [1]
    prompt = captured[0]
    # all three in-scope memories present despite zero lexical overlap
    assert "CRLF" in prompt and "brace grouping" in prompt and "WAL" in prompt


def test_scoping_excludes_other_projects_and_current_conversation(store):
    captured = []
    stub_model("[]", capture=captured)
    run(select_memories(store, "anything", top_k=5, project_id="p1",
                        exclude_conversation_id="c1", model="stub/flash"))
    prompt = captured[0]
    assert "another project" not in prompt      # p2 filtered
    assert "CRLF" not in prompt                 # c1 excluded
    assert "WAL" in prompt                      # c2 kept


def test_empty_corpus_makes_no_model_call():
    path = os.path.join(tempfile.mkdtemp(prefix="aeve_sel_"), "empty.db")
    s = SQLiteStore(filepath=path)
    called = []

    async def _boom(**kw):
        called.append(1)
        raise AssertionError("model must not be called on an empty corpus")
    litellm.acompletion = _boom
    assert run(select_memories(s, "anything", model="stub/flash")) == []
    assert not called


def test_model_returning_nothing_relevant_yields_no_context(store):
    stub_model("[]")
    assert run(select_memories(store, "unrelated", top_k=5, project_id="p1",
                               model="stub/flash")) == []


# --------------------------------------------------------------------------- #
# degradation — must never crash or silently blank out
# --------------------------------------------------------------------------- #

def test_degrades_when_selector_raises(store):
    stub_model(RuntimeError("provider 500"))
    ids = run(select_memories(store, "crlf patch_tool", top_k=2,
                              project_id="p1", model="stub/flash"))
    assert ids and len(ids) <= 2       # fell back to ranking order, not silence


def test_degrades_when_selector_is_incoherent(store):
    stub_model("I'm sorry, as an AI language model I cannot help with that "
               "particular request, but here is a poem about databases.")
    ids = run(select_memories(store, "wal sqlite", top_k=2, project_id="p1",
                              model="stub/flash"))
    assert ids and len(ids) <= 2


def test_no_model_configured_still_returns_candidates(store):
    litellm.acompletion = None          # any call would TypeError
    ids = run(select_memories(store, "crlf", top_k=2, project_id="p1",
                              model=None))
    assert ids and len(ids) <= 2


# --------------------------------------------------------------------------- #
# large corpus -> prefilter path
# --------------------------------------------------------------------------- #

def test_large_corpus_uses_fts_prefilter(store):
    for i in range(40):
        store.add_entry(f"Routine maintenance number {i} in module m{i}.",
                        ["filler"], f"body {i}", project_id="p1",
                        conversation_id="c3")
    captured = []
    stub_model("[3]", capture=captured)
    ids = run(select_memories(store, "WAL busy timeout database", top_k=5,
                              project_id="p1", model="stub/flash",
                              full_scan_max=10, prefilter_k=8))
    assert ids == [3]
    # prefilter must have narrowed the pool well below the corpus size
    assert captured[0].count("\n") < 44


def test_prefilter_miss_falls_back_to_recent(store):
    for i in range(40):
        store.add_entry(f"Routine maintenance number {i}.", ["filler"],
                        f"body {i}", project_id="p1", conversation_id="c3")
    captured = []
    stub_model("[]", capture=captured)
    run(select_memories(store, "qqqq zzzz vvvv", top_k=5, project_id="p1",
                        model="stub/flash", full_scan_max=10, prefilter_k=5))
    # no lexical hits, but the model still gets something recent to judge
    assert "Routine maintenance" in captured[0]
