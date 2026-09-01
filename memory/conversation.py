"""
Working memory: the running conversation, kept verbatim.

This is the half that was missing. `MemoryPipeline` is long-term memory - it
answers "what is relevant to this?" by similarity. Nothing answered "what did
we just do?", because that is a *recency* question and cosine distance has no
opinion about recency. So every request built a fresh two-message array
(system + task) and turn 5 could not see turn 4. "Try again from where you
left off" had, literally, nothing to work with.

Design notes:

* Verbatim and ordered. No embedding, no scoring, no retrieval. A list.
* Append-only, which is also what makes prompt caching possible: a stable
  prefix is a cache hit, and a rewritten history is not.
* Separate from `entries`. Long-term memory holds distilled records of finished
  tasks; this holds raw turns of an ongoing one. Conflating them is what made
  the retrieval corpus mostly copies of past user prompts.
* Compaction summarises the oldest turns and keeps the tail intact, rather than
  dropping messages - a dropped message is indistinguishable from one that
  never happened, which is how an agent ends up confidently redoing work.
"""
from __future__ import annotations

import sqlite3
import time
from typing import Dict, List, Optional

from memory.db import connect as _connect
from memory.logger import get_logger

logger = get_logger(__name__)

#: Rough chars-per-token. Only used to decide when to compact, so being 20%
#: off costs a slightly early or late compaction and nothing else.
_CHARS_PER_TOKEN = 4

DEFAULT_HISTORY_TOKENS = 12000
#: turns at the tail that are never compacted, however tight the budget
KEEP_VERBATIM_TURNS = 6

# --------------------------------------------------------------------------- #
# Retention.
#
# `conversation_turns` had no policy at all: `clear()` is per-conversation and
# has no caller, so every turn of every conversation ever held lived forever,
# and `load()` read ALL of them for a conversation before throwing away all but
# the last 12k tokens in Python. A long-running chat therefore paid a linearly
# growing SQLite read on every single request to produce a fixed-size result.
#
# Two bounds, both of which the code below applies to itself:
#   * load() asks SQL for at most MAX_LOAD_TURNS rows, newest first;
#   * append() periodically drops turns that are older than the age cap or
#     beyond the per-conversation count cap.
# --------------------------------------------------------------------------- #

#: Rows load() will read for one conversation. A turn has to average under
#: ~30 tokens for 400 of them to fit DEFAULT_HISTORY_TOKENS, so at the default
#: budget this cap cannot bite before the token budget does — it exists so that
#: a caller asking for a huge budget, or a conversation with 100k tiny turns,
#: still gets a bounded query.
DEFAULT_MAX_LOAD_TURNS = 400

#: Retention. A turn is cheap on its own and ruinous in aggregate. The count cap
#: is DEFAULT_MAX_LOAD_TURNS: load() (and elided_before) never surface more than
#: that many turns, so anything kept beyond it only ever grows the table without
#: ever being read back. KEEP_VERBATIM_TURNS is always retained on top of the
#: cap, so a conversation is never pruned to nothing (see prune()). The age cap
#: catches a conversation that goes quiet well before it reaches the count — a
#: quarter of a year is long past the point where "what did we just do" is the
#: question being asked. Either cap set to 0 is off.
DEFAULT_MAX_TURNS_PER_CONVERSATION = DEFAULT_MAX_LOAD_TURNS
DEFAULT_MAX_TURN_AGE_DAYS = 90
DEFAULT_PRUNE_EVERY = 50


class ConversationStore:
    """Turn log for one database file, keyed by conversation id."""

    def __init__(self, filepath: str,
                 max_load_turns: int = DEFAULT_MAX_LOAD_TURNS,
                 max_turns_per_conversation: int = DEFAULT_MAX_TURNS_PER_CONVERSATION,
                 max_age_days: int = DEFAULT_MAX_TURN_AGE_DAYS,
                 prune_every: int = DEFAULT_PRUNE_EVERY):
        self.filepath = filepath
        self.max_load_turns = max_load_turns
        self.max_turns_per_conversation = max_turns_per_conversation
        self.max_age_days = max_age_days
        self.prune_every = prune_every
        self._writes_since_prune = 0
        self._init_db()

    # ---------------------------------------------------------------- schema
    def _init_db(self) -> None:
        with _connect(self.filepath) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS conversation_turns (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id TEXT NOT NULL,
                    project_id      TEXT,
                    seq             INTEGER NOT NULL,
                    role            TEXT NOT NULL,
                    content         TEXT NOT NULL,
                    created_at      REAL NOT NULL
                )
            """)
            # the only query pattern: everything for one conversation, in order
            conn.execute("""CREATE INDEX IF NOT EXISTS idx_turns_conv
                            ON conversation_turns(conversation_id, seq)""")
            # retention sweeps the whole table by age, across conversations, so
            # it cannot use the index above; without this it is a full scan of
            # exactly the table it is there to keep small
            conn.execute("""CREATE INDEX IF NOT EXISTS idx_turns_created
                            ON conversation_turns(created_at)""")
            # A UNIQUE(conversation_id, seq) backstop for the append race: even
            # if two writers computed the same MAX(seq)+1, the second INSERT now
            # fails and retries instead of producing a duplicate seq that makes
            # ORDER BY seq nondeterministic. Best-effort on an old DB that may
            # already hold duplicates.
            try:
                conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS uq_turns_seq
                                ON conversation_turns(conversation_id, seq)""")
            except sqlite3.Error as e:
                logger.warning(f"Could not add unique seq index (pre-existing "
                               f"duplicates?): {e}")
            conn.commit()

    # ----------------------------------------------------------------- write
    def append(self, conversation_id: str, role: str, content: str,
               project_id: Optional[str] = None) -> Optional[int]:
        """
        Add one turn. Never raises: losing a turn is bad, but failing a
        completed task because bookkeeping failed is worse.
        """
        if not conversation_id or not content:
            return None
        # Compute-then-insert seq is a read-modify-write; BEGIN IMMEDIATE takes
        # the write lock up front so two concurrent appends serialise instead of
        # both reading the same MAX(seq). The UNIQUE index is the backstop, and
        # a couple of retries cover the rare loser.
        for attempt in range(3):
            try:
                with _connect(self.filepath) as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    seq = conn.execute(
                        "SELECT COALESCE(MAX(seq), 0) + 1 FROM conversation_turns "
                        "WHERE conversation_id = ?", (conversation_id,)).fetchone()[0]
                    cur = conn.execute(
                        "INSERT INTO conversation_turns "
                        "(conversation_id, project_id, seq, role, content, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (conversation_id, project_id, seq, role, content, time.time()))
                    conn.commit()
                    turn_id = cur.lastrowid
                self._maybe_prune()
                return turn_id
            except sqlite3.IntegrityError:
                continue          # lost the seq race; recompute and retry
            except sqlite3.Error as e:
                logger.warning(f"Could not append turn to {conversation_id}: {e}")
                return None
        logger.warning(f"Gave up appending turn to {conversation_id} after retries")
        return None

    # ------------------------------------------------------------- retention
    def prune(self, max_turns_per_conversation: Optional[int] = None,
              max_age_days: Optional[int] = None) -> int:
        """
        Drop turns past the age and per-conversation count caps. Returns how
        many rows went.

        Both passes keep the newest KEEP_VERBATIM_TURNS of every conversation
        unconditionally, including a conversation that has been idle past the
        age cap. That is not politeness: `_fit` guarantees the model is TOLD
        when older turns are missing, and a conversation pruned down to nothing
        looks identical to one that never happened — which is precisely how an
        agent ends up confidently redoing work (see the module docstring).

        The caps are expressed against MAX(seq) rather than by counting rows, so
        each pass is one statement; a gap in seq (a lost append race) only ever
        makes it keep slightly more, never less.
        """
        max_turns = (self.max_turns_per_conversation
                     if max_turns_per_conversation is None
                     else max_turns_per_conversation)
        max_age_days = self.max_age_days if max_age_days is None else max_age_days
        removed = 0
        try:
            with _connect(self.filepath) as conn:
                if max_age_days and max_age_days > 0:
                    cutoff = time.time() - max_age_days * 86400.0
                    cur = conn.execute(
                        "DELETE FROM conversation_turns WHERE created_at < ? AND seq <= "
                        "(SELECT MAX(seq) FROM conversation_turns t2 WHERE "
                        " t2.conversation_id = conversation_turns.conversation_id) - ?",
                        (cutoff, KEEP_VERBATIM_TURNS))
                    removed += cur.rowcount
                if max_turns and max_turns > 0:
                    keep = max(max_turns, KEEP_VERBATIM_TURNS)
                    cur = conn.execute(
                        "DELETE FROM conversation_turns WHERE seq <= "
                        "(SELECT MAX(seq) FROM conversation_turns t2 WHERE "
                        " t2.conversation_id = conversation_turns.conversation_id) - ?",
                        (keep,))
                    removed += cur.rowcount
                conn.commit()
        except sqlite3.Error as e:
            logger.warning(f"Conversation retention pass failed: {e}")
            return 0
        if removed:
            logger.info(f"Conversation retention evicted {removed} turn(s) "
                        f"(older than {max_age_days}d, or beyond {max_turns} "
                        f"per conversation).")
        return removed

    def _maybe_prune(self) -> None:
        """Retention belongs to the store: `append` is the only writer, and a
        policy enforced by callers is a policy the unattended caller skips."""
        if not self.prune_every or self.prune_every <= 0:
            return
        self._writes_since_prune += 1
        if self._writes_since_prune < self.prune_every:
            return
        self._writes_since_prune = 0
        try:
            self.prune()
        except Exception as e:
            # Deliberately broad, and it matters here: this runs after a
            # COMMITTED insert but inside append()'s try, so anything escaping
            # would be reported as "could not append turn" and the caller would
            # believe it lost a turn that is actually on disk.
            logger.warning(f"Conversation retention pass failed: {e}")

    def clear(self, conversation_id: str) -> int:
        try:
            with _connect(self.filepath) as conn:
                cur = conn.execute(
                    "DELETE FROM conversation_turns WHERE conversation_id = ?",
                    (conversation_id,))
                conn.commit()
                return cur.rowcount
        except sqlite3.Error as e:
            logger.warning(f"Could not clear {conversation_id}: {e}")
            return 0

    # ------------------------------------------------------------------ read
    @staticmethod
    def _begins_mid_history(rows) -> bool:
        """True when turns before the oldest row read are simply gone.

        `prune` deletes old turns outright, so a window well under the read cap
        can still be missing its beginning — and that case must produce the same
        elision note the cap does, or a pruned conversation reads to the model
        as one that started at turn 41. seq is 1 for the first turn of every
        conversation, so an oldest-loaded seq above 1 is the proof.
        """
        return bool(rows) and rows[0][-1] is not None and rows[0][-1] > 1

    def load(self, conversation_id: str,
             max_tokens: int = DEFAULT_HISTORY_TOKENS) -> List[Dict[str, str]]:
        """
        The conversation as chat messages, oldest first, trimmed to a budget.

        Returns [] for an unknown conversation, which is the correct state for
        the first turn and must not be treated as an error.

        The SQL is bounded rather than the Python: this used to read every turn
        of the conversation and then slice, so the cost of producing a fixed 12k
        tokens grew with the whole history — on a chat that had been running for
        weeks, most of the bytes read were discarded microseconds later.
        """
        if not conversation_id:
            return []
        cap = max(int(self.max_load_turns or 0), KEEP_VERBATIM_TURNS)
        try:
            with _connect(self.filepath) as conn:
                # newest-first with LIMIT cap+1: the +1 row is not returned, it
                # is the evidence that older turns exist. Without it a capped
                # read whose window happens to fit the budget would return a
                # complete-looking history with turns silently missing.
                rows = conn.execute(
                    "SELECT role, content, seq FROM conversation_turns "
                    "WHERE conversation_id = ? ORDER BY seq DESC LIMIT ?",
                    (conversation_id, cap + 1)).fetchall()
        except sqlite3.Error as e:
            logger.warning(f"Could not load {conversation_id}: {e}")
            return []

        rows.reverse()                              # back to oldest-first
        truncated = len(rows) > cap
        if truncated:
            rows = rows[-cap:]
            logger.info(f"History read capped at {cap} turn(s) for "
                        f"{conversation_id}; older turns elided.")
        messages = [{"role": r, "content": c} for r, c, _ in rows if c]
        return self._fit(messages, max_tokens,
                         truncated=truncated or self._begins_mid_history(rows))

    def turn_count(self, conversation_id: str) -> int:
        if not conversation_id:
            return 0
        try:
            with _connect(self.filepath) as conn:
                return conn.execute(
                    "SELECT COUNT(*) FROM conversation_turns WHERE conversation_id = ?",
                    (conversation_id,)).fetchone()[0]
        except sqlite3.Error:
            return 0

    # -------------------------------------------------------------- trimming
    @staticmethod
    def _tokens(messages: List[Dict[str, str]]) -> int:
        return sum(len(m.get("content", "")) for m in messages) // _CHARS_PER_TOKEN

    #: stable text — deliberately WITHOUT the dropped count, because the count
    #: changes every turn and this note sits at the head of the prompt, so a
    #: varying count would bust the prefix cache on every request from the first
    #: compaction on (item 20). The count goes to the log instead.
    _ELISION_NOTE = (
        "[Some earlier turns in this conversation are not shown because the "
        "history exceeded its token budget. If you need something from before "
        "this point, say so rather than assuming it did not happen.]")

    @staticmethod
    def _truncate_message(m: Dict[str, str], max_chars: int) -> Dict[str, str]:
        c = m.get("content", "")
        if len(c) <= max_chars:
            return m
        keep = max(1, max_chars // 2)
        elided = len(c) - 2 * keep
        return {**m, "content": (c[:keep] +
                                 f"\n…[{elided} characters elided]…\n" + c[-keep:])}

    @classmethod
    def _enforce_budget(cls, messages: List[Dict[str, str]],
                        max_tokens: int) -> List[Dict[str, str]]:
        """
        Guarantee the returned list fits, by truncating message BODIES.

        The verbatim tail can itself exceed the budget — one pasted 400KB file
        and every later turn shipped it until the provider returned
        `context_length_exceeded`, permanently bricking the conversation with no
        way for the user to know why. A truncated turn still tells the model the
        turn happened; an oversized return does not survive at all. Turns are
        shrunk, never dropped.
        """
        if not messages or cls._tokens(messages) <= max_tokens:
            return messages
        budget_chars = max_tokens * _CHARS_PER_TOKEN
        for _ in range(4):                       # converges fast; bounded anyway
            per = max(120, budget_chars // max(1, len(messages)))
            messages = [cls._truncate_message(m, per) for m in messages]
            if cls._tokens(messages) <= max_tokens:
                break
            budget_chars = max(budget_chars // 2, 120 * len(messages))
        return messages

    @classmethod
    def _keep_partition(cls, messages: List[Dict[str, str]], max_tokens: int
                        ) -> tuple[int, List[Dict[str, str]]]:
        """
        Split messages into (dropped_count, kept) under the token budget.

        `kept` is the verbatim tail plus as many older turns as fit, oldest
        first; `dropped_count` is how many older turns did not make it. This is
        the single definition of "what is still shown verbatim" — `_fit` renders
        it, and `elided_before` reads its boundary timestamp so retrieval can
        tell which of THIS conversation's memories have scrolled out of working
        memory (and are therefore safe, and useful, to recall from long-term).
        """
        tail = messages[-KEEP_VERBATIM_TURNS:]
        head = messages[:-KEEP_VERBATIM_TURNS]

        # grow the verbatim tail backwards while it still fits — but only if the
        # tail has not already blown the budget (else `budget` is negative and
        # the loop is a no-op anyway)
        budget = max_tokens - cls._tokens(tail)
        kept_extra: List[Dict[str, str]] = []
        if budget > 0:
            for msg in reversed(head):
                cost = len(msg.get("content", "")) // _CHARS_PER_TOKEN
                if cost > budget:
                    break
                kept_extra.insert(0, msg)
                budget -= cost

        dropped = len(head) - len(kept_extra)
        return dropped, kept_extra + tail

    @classmethod
    def _fit(cls, messages: List[Dict[str, str]],
             max_tokens: int, truncated: bool = False) -> List[Dict[str, str]]:
        """
        Keep the newest turns whole; replace the older ones with one note; and
        as a final guarantee, cap message bodies so the whole thing fits.

        `truncated` says older turns are missing before this function even ran —
        cut by load()'s row cap, or deleted by retention. It forces the elision
        note even when what was read fits the budget, because from the model's
        side those turns are just as absent as compacted ones, and "not shown"
        must never be presented as "did not happen".
        """
        if not messages or (not truncated and cls._tokens(messages) <= max_tokens):
            return messages

        dropped, kept = cls._keep_partition(messages, max_tokens)
        if dropped > 0 or truncated:
            logger.info(f"History compacted: {dropped} older message(s) elided"
                        f"{'; earlier turns are absent entirely' if truncated else ''}.")
            result = [{"role": "user", "content": cls._ELISION_NOTE}] + kept
        else:
            result = messages

        # The tail (or a single pasted message in it) may still be over budget.
        return cls._enforce_budget(result, max_tokens)

    def elided_before(self, conversation_id: str,
                      max_tokens: int = DEFAULT_HISTORY_TOKENS
                      ) -> Optional[float]:
        """
        The boundary timestamp between what is still verbatim in working memory
        and what has scrolled out of it.

        Returns the `created_at` of the OLDEST turn still shown verbatim, so a
        retrieval caller can treat this conversation's long-term entries created
        *before* it as reachable (their turns are elided — the distilled copy is
        the only copy left) while still skipping entries created at/after it
        (those turns are already in the prompt, so recalling them pays twice).

        Returns None when nothing was elided — the whole conversation still fits
        in working memory, so every turn is verbatim and long-term should stay
        fully excluded, exactly as it was before this method existed.
        """
        if not conversation_id:
            return None
        cap = max(int(self.max_load_turns or 0), KEEP_VERBATIM_TURNS)
        try:
            with _connect(self.filepath) as conn:
                # the same bounded read `load` does, for the same reason, and it
                # must stay the same read: this answers "where is the verbatim
                # boundary" about the window `load` actually returns
                rows = conn.execute(
                    "SELECT role, content, created_at, seq FROM conversation_turns "
                    "WHERE conversation_id = ? ORDER BY seq DESC LIMIT ?",
                    (conversation_id, cap + 1)).fetchall()
        except sqlite3.Error as e:
            logger.warning(f"Could not read window for {conversation_id}: {e}")
            return None

        rows.reverse()
        truncated = len(rows) > cap
        if truncated:
            rows = rows[-cap:]
        truncated = truncated or self._begins_mid_history(rows)
        msgs = [{"role": r, "content": c, "created_at": ts}
                for r, c, ts, _ in rows if c]
        # Same gate as _fit: if it all fits AND nothing was cut in SQL, nothing
        # is elided.
        if not msgs or (not truncated and self._tokens(msgs) <= max_tokens):
            return None

        dropped, kept = self._keep_partition(msgs, max_tokens)
        if dropped <= 0 and not truncated:
            return None
        stamps = [m["created_at"] for m in kept if m.get("created_at") is not None]
        return min(stamps) if stamps else None
