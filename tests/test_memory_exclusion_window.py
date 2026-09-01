"""
Fix #1 — the same-conversation-old retrieval gap.

Before: long-term retrieval excluded the ENTIRE current conversation
(`exclude_conversation_id`), on the theory that its turns are already verbatim
in working memory. True for RECENT turns; false once a turn scrolls out of the
working-memory window, where the distilled long-term copy is the only copy left.
So work done earlier in the current conversation became unreachable from within
that conversation — visible only from a *different* chat.

The fix threads a timestamp boundary (`exclude_conversation_after`,
= ConversationStore.elided_before) so retrieval excludes only the conversation's
recent (still-verbatim) memories and keeps its older (elided) ones reachable.

No API calls: these are pure store/window tests.
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from memory.sqlite_store import SQLiteStore          # noqa: E402
from memory.conversation import ConversationStore     # noqa: E402
from memory.db import connect as _connect             # noqa: E402


# --------------------------------------------------------------------------- #
# store-level: list_summaries / search_fts honour the time boundary
# --------------------------------------------------------------------------- #

def _store():
    path = os.path.join(tempfile.mkdtemp(prefix="aeve_win_"), "m.db")
    s = SQLiteStore(filepath=path)
    # current conversation, an OLD memory (elided) and a RECENT one (verbatim)
    s.add_entry("Old task: wrote the CRLF conversion in the patch tool.",
                ["crlf"], "old raw", project_id="p1",
                conversation_id="cur", created_at=1000.0)
    s.add_entry("Recent task: added a CRLF regression test.",
                ["crlf"], "recent raw", project_id="p1",
                conversation_id="cur", created_at=2000.0)
    # a different conversation in the same project
    s.add_entry("Other chat: CRLF handling in the exporter.",
                ["crlf"], "other raw", project_id="p1",
                conversation_id="other", created_at=1500.0)
    return s


def test_list_summaries_whole_conversation_excluded_without_cutoff():
    s = _store()
    got = {e["id"] for e in s.list_summaries(
        project_id="p1", exclude_conversation_id="cur")}
    # both current-conversation entries hidden, other-conversation kept
    assert 1 not in got and 2 not in got
    assert 3 in got


def test_list_summaries_cutoff_keeps_old_current_conversation_entry():
    s = _store()
    got = {e["id"] for e in s.list_summaries(
        project_id="p1", exclude_conversation_id="cur",
        exclude_conversation_after=1500.0)}
    # OLD current-conversation entry (t=1000 < cutoff) is now reachable...
    assert 1 in got
    # ...RECENT one (t=2000 >= cutoff) is still hidden (it's in working memory)...
    assert 2 not in got
    # ...and the other conversation is unaffected.
    assert 3 in got


def test_search_fts_cutoff_keeps_old_current_conversation_entry():
    s = _store()
    hits_all = {cid for cid, _ in s.search_fts(
        "CRLF", top_k=10, project_id="p1", exclude_conversation_id="cur")}
    assert 1 not in hits_all and 2 not in hits_all and 3 in hits_all

    hits_win = {cid for cid, _ in s.search_fts(
        "CRLF", top_k=10, project_id="p1", exclude_conversation_id="cur",
        exclude_conversation_after=1500.0)}
    assert 1 in hits_win        # old, elided -> reachable
    assert 2 not in hits_win     # recent, verbatim -> hidden
    assert 3 in hits_win         # other conversation


def test_cutoff_at_boundary_is_exclusive_on_the_new_side():
    """created_at == cutoff counts as 'still verbatim' (>=), so it stays hidden;
    strictly older is reachable."""
    s = _store()
    got = {e["id"] for e in s.list_summaries(
        project_id="p1", exclude_conversation_id="cur",
        exclude_conversation_after=2000.0)}
    assert 1 in got              # 1000 < 2000 -> reachable
    assert 2 not in got          # 2000 >= 2000 -> hidden


# --------------------------------------------------------------------------- #
# ConversationStore.elided_before: the boundary itself
# --------------------------------------------------------------------------- #

def _convo_with_turns(stamps, content_len=200):
    """Build a conversation whose turns have explicit created_at values."""
    path = os.path.join(tempfile.mkdtemp(prefix="aeve_conv_"), "c.db")
    cs = ConversationStore(filepath=path)
    body = "x" * content_len
    with _connect(path) as conn:
        for i, ts in enumerate(stamps):
            role = "user" if i % 2 == 0 else "assistant"
            conn.execute(
                "INSERT INTO conversation_turns "
                "(conversation_id, project_id, seq, role, content, created_at) "
                "VALUES (?,?,?,?,?,?)",
                ("k", "p1", i + 1, role, body, ts))
        conn.commit()
    return cs


def test_elided_before_none_when_nothing_overflows():
    # three short turns, generous budget -> nothing elided
    cs = _convo_with_turns([1000.0, 1001.0, 1002.0], content_len=10)
    assert cs.elided_before("k", max_tokens=10_000) is None


def test_elided_before_returns_boundary_when_history_overflows():
    # 8 turns, tiny budget so only the last 6 (KEEP_VERBATIM_TURNS) survive
    stamps = [1000.0 + i for i in range(8)]           # 1000..1007
    cs = _convo_with_turns(stamps, content_len=200)
    cutoff = cs.elided_before("k", max_tokens=100)
    assert cutoff is not None
    # oldest two turns (1000, 1001) are dropped; boundary is the 3rd (1002)
    assert cutoff == 1002.0


def test_elided_before_boundary_separates_dropped_from_kept():
    stamps = [1000.0 + i for i in range(8)]
    cs = _convo_with_turns(stamps, content_len=200)
    cutoff = cs.elided_before("k", max_tokens=100)
    dropped = [t for t in stamps if t < cutoff]
    kept = [t for t in stamps if t >= cutoff]
    # every dropped turn is strictly older than the boundary; kept are newer/eq
    assert dropped == [1000.0, 1001.0]
    assert kept == [1002.0, 1003.0, 1004.0, 1005.0, 1006.0, 1007.0]


def test_elided_before_unknown_conversation_is_none():
    cs = _convo_with_turns([1000.0], content_len=10)
    assert cs.elided_before("does-not-exist", max_tokens=10) is None


def test_end_to_end_within_conversation_reaches_its_own_old_memory():
    """The bug, end to end: from WITHIN 'cur' the old memory is excluded with the
    whole-conversation rule but reachable once a cutoff models the window."""
    s = _store()
    # simulate: everything from 1500 onward is still in working memory
    reachable = {e["id"] for e in s.list_summaries(
        project_id="p1", exclude_conversation_id="cur",
        exclude_conversation_after=1500.0)}
    assert 1 in reachable, "old same-conversation memory must be recoverable"
