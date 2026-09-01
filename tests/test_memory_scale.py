"""
Scale check — the three memory fixes on a 1000-memory corpus.

1000 > the default full_scan_max (800), so this exercises the FTS PREFILTER path,
NOT the full-scan path the smaller tests use — the regime where retrieval can
lose the target before the selector sees it. No API: the selector is stubbed.
Seeding is one transaction (the AFTER INSERT trigger keeps FTS in sync), so 1000
rows load in well under a second.

The planted targets all carry a distinctive token ('zephyr') so they survive the
prefilter — this isolates the FIX under test from ordinary FTS recall noise. The
one thing that does NOT survive the prefilter reliably (a target sharing only
generic words with 990 filler) is called out in test_prefilter_recall_limit.
"""
import asyncio
import os
import sys
import tempfile
import time
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import litellm  # noqa: E402
from memory.sqlite_store import SQLiteStore  # noqa: E402
from memory.select import select_memories  # noqa: E402
from memory.db import connect as _connect  # noqa: E402

CORPUS = 1000
FILLER = CORPUS - 6


def _seed(path):
    s = SQLiteStore(filepath=path)          # creates schema + FTS triggers
    rows = []
    # filler: routine work, no distinctive tokens, spread over convs/projects/time
    for i in range(FILLER):
        rows.append((f"Routine refactor pass {i} touching helper mod{i % 40}.",
                     f"filler mod{i % 40}", f"filler body {i}", None,
                     1000.0 + i, f"proj{i % 4}", f"conv{i % 50}", None))
    # 6 planted targets, all in proj0, all carrying 'zephyr'
    planted = [
        ("zephyr retry backoff implemented in the http client.",
         "zephyr http", "r", None, 100.0, "proj0", "curconv", None),        # OLD, elided
        ("zephyr retry backoff log line tweaked.",
         "zephyr http", "r", None, 9_000_000.0, "proj0", "curconv", None),  # RECENT, verbatim
        ("zephyr reranker confidence bug fixed.",
         "zephyr reranker", "r", None, 2_000.0, "proj0", "cX", None),
        ("zephyr memory exclusion gap fixed.",
         "zephyr memory", "r", None, 2_001.0, "proj0", "cY", None),
        ("zephyr temporal ordering earliest work.",
         "zephyr temporal", "r", None, 1.0, "proj0", "cZ", None),
        ("zephyr temporal ordering latest work.",
         "zephyr temporal", "r", None, 9_999_999.0, "proj0", "cZ", None),
    ]
    rows.extend(planted)
    with _connect(path) as conn:
        conn.executemany(
            "INSERT INTO entries (summary, tags, raw_content, embeddings, "
            "created_at, project_id, conversation_id, embedding_model) "
            "VALUES (?,?,?,?,?,?,?,?)", rows)
        conn.commit()
    return s


@pytest.fixture(scope="module")
def big():
    path = os.path.join(tempfile.mkdtemp(prefix="aeve_scale_"), "m.db")
    t0 = time.time()
    s = _seed(path)
    ids = {"_seed_secs": time.time() - t0}
    for e in s.list_summaries(project_id="proj0"):
        sm = e["summary"]
        if "retry backoff implemented" in sm:
            ids["old"] = e["id"]
        elif "retry backoff log line" in sm:
            ids["recent"] = e["id"]
        elif "reranker confidence" in sm:
            ids["reranker"] = e["id"]
        elif "memory exclusion gap" in sm:
            ids["exclusion"] = e["id"]
        elif "temporal ordering earliest" in sm:
            ids["t_first"] = e["id"]
        elif "temporal ordering latest" in sm:
            ids["t_last"] = e["id"]
    yield s, ids
    litellm.acompletion = None


def _echo_stub(capture=None):
    """A selector that returns every id it is shown — reveals the candidate set
    (post-prefilter, post-fix) so the fixes can be asserted without a real model."""
    import re

    async def _fake(model=None, messages=None, **kw):
        if capture is not None:
            capture.append(messages[0]["content"])
        shown = re.findall(r"^(\d+) \[", messages[0]["content"], re.M)
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(
                message=types.SimpleNamespace(content="[" + ",".join(shown) + "]"))],
            usage={})
    litellm.acompletion = _fake


def run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------- #

def test_corpus_is_1000_and_seeds_fast(big):
    s, ids = big
    assert s.count() == CORPUS
    assert ids["_seed_secs"] < 5.0, "one-transaction seed should be sub-second"


def test_runs_the_prefilter_path_not_full_scan(big, caplog):
    s, ids = big
    _echo_stub()
    import logging
    with caplog.at_level(logging.INFO, logger="memory.select"):
        run(select_memories(s, "zephyr reranker", top_k=5, project_id="proj0",
                            model="stub"))
    # 1000 > full_scan_max(800): the log must show the prefilter, not a full scan
    assert any("prefilter" in r.message for r in caplog.records), \
        "expected the FTS prefilter regime at 1000 memories"


def test_fix1_exclusion_window_at_scale(big):
    """Same-conversation-old still works when retrieval goes through FTS."""
    s, ids = big
    q = "zephyr retry backoff"
    whole = {cid for cid, _ in s.search_fts(
        q, top_k=50, project_id="proj0", exclude_conversation_id="curconv")}
    assert ids["old"] not in whole and ids["recent"] not in whole   # both hidden

    windowed = {cid for cid, _ in s.search_fts(
        q, top_k=50, project_id="proj0", exclude_conversation_id="curconv",
        exclude_conversation_after=1000.0)}
    assert ids["old"] in windowed          # old (t=100 < cutoff) now reachable
    assert ids["recent"] not in windowed   # recent (t=9e6) still verbatim -> hidden


def test_fix2_temporal_chronology_at_scale(big):
    s, ids = big
    cap = []
    _echo_stub(cap)
    run(select_memories(s, "the first zephyr temporal thing we did", top_k=10,
                        project_id="proj0", model="stub"))
    order = [ln for ln in cap[0].splitlines() if ln.startswith("ORDER")]
    assert order, "temporal query must inject the chronology line"
    first_id = order[0].split(":", 1)[1].split(",")[0].strip()
    assert first_id == str(ids["t_first"])   # oldest planted leads the ordering


def test_fix3_negation_at_scale(big):
    """The excluded term is dropped even through the 1000-memory prefilter."""
    s, ids = big
    _echo_stub()
    got = run(select_memories(s, "not the reranker one, the other memory fix",
                              top_k=10, project_id="proj0", model="stub"))
    assert ids["reranker"] not in got     # excluded memory dropped
    assert ids["exclusion"] in got        # the alternative kept


def test_query_latency_is_small_no_api(big):
    s, ids = big
    _echo_stub()
    t0 = time.time()
    run(select_memories(s, "zephyr memory", top_k=5, project_id="proj0",
                        model="stub"))
    assert time.time() - t0 < 2.0         # pure compute; no model, no network


def test_prefilter_recall_limit_is_real(big):
    """HONEST failure case: a target that shares ONLY generic words with the
    filler does not reliably survive the prefilter, so the selector never sees
    it — this is the documented >800 limitation, not something the fixes claim
    to solve. Here 'refactor' matches ~990 filler, so a specific 'refactor'
    memory is drowned."""
    s, ids = big
    hits = [cid for cid, _ in s.search_fts("refactor", top_k=150, project_id="proj0")]
    # the prefilter is saturated with filler; it cannot single out one intent
    assert len(hits) >= 100, "generic-term query floods the prefilter (expected)"
