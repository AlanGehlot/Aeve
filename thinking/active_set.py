"""
Active-set referential grounding — resolving "edit it", "that file", "the timelog".

People do not name things in full. They say "read the timelog of this thing",
"edit it", "run it again", and expect the agent to know what "it" is, because a
human collaborator would. An agent that answers "which file do you mean?" every
time is exhausting; one that guesses wrong is worse. The fix is neither more
context nor more questions — it is a small, ranked list of what this session has
actually touched, put in front of the model at the moment it has to resolve a
pronoun.

**References, never content.** An entry is `{path, tags, action, turn, summary}`
— a pointer. When a reference resolves, the file is read fresh from disk. Caching
bytes here would hand the model a stale copy of the very file it is editing,
which is the one failure mode worse than not knowing what "it" means.

**Bounded by count, weighted by recency.** ~15 entries, sorted by the turn they
were last touched. The last few turns rank highest, but nothing is hard-deleted
at the window edge: "it" occasionally reaches eight turns back, and a list that
forgets on a fixed schedule is wrong exactly when the user is surprised by it.

**Cache-safe by construction.** The block changes every turn (recency moves), so
it must sit at the very END of the message list, outside the cached prefix. See
`render_block`'s note — this is the single easiest thing to get wrong here, and
getting it wrong silently re-bills the entire conversation on every turn.

The store is process-local and keyed by `conversation_id`. It is a convenience
layer over signals Aeve already emits (`note_file_written`, tool dispatch, the
profiler's report path), not a new source of truth.
"""
from __future__ import annotations

import os
import re
import threading
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

try:
    from memory.logger import get_logger
    logger = get_logger(__name__)
except Exception:                                    # pragma: no cover
    import logging
    logger = logging.getLogger(__name__)

READ, WRITE, RUN = "read", "write", "run"

#: Defaults; overridden per call from config (active_set_max / _window).
MAX_ENTRIES = 15
WINDOW = 6

#: Bound on the rendered block. The spec's budget is ~400 tokens; this is the
#: character equivalent, enforced by truncation so a pathological session cannot
#: quietly turn a cheap block into an expensive one.
MAX_BLOCK_CHARS = 1600

# --------------------------------------------------------------------------- #
# Ambient turn/conversation binding.
#
# The executor notes a file the moment a tool touches it, several call frames
# below anything that knows which conversation is running. Threading a
# conversation id and turn number through every tool signature would touch a
# dozen call sites for a value that is constant for the whole request, so it is
# bound once per request instead. ContextVar rather than a global: concurrent
# requests in one process get their own binding.
# --------------------------------------------------------------------------- #
_BOUND: ContextVar[Optional[Tuple[str, int]]] = ContextVar("aeve_active_set_bound",
                                                           default=None)


def bind(conversation_id: str, turn: int) -> None:
    """Declare which conversation and turn subsequent `note()` calls belong to."""
    _BOUND.set((conversation_id or "default", int(turn)))


def bound() -> Optional[Tuple[str, int]]:
    return _BOUND.get()


# --------------------------------------------------------------------------- #
# Tag derivation
# --------------------------------------------------------------------------- #

#: Path patterns worth a specific vocabulary. These exist so that "the timelog"
#: finds `logs/perf-2026-08-18.md` — the user's word and the file's name share
#: no substring, and only a tag can bridge that.
_PATH_TAGS: List[Tuple[re.Pattern, Tuple[str, ...]]] = [
    (re.compile(r"(^|[/\\])logs?[/\\]"),          ("log",)),
    (re.compile(r"perf[-_]"),                      ("perf", "timing", "timelog",
                                                    "profile")),
    (re.compile(r"(^|[/\\])(tests?|spec)[/\\]"),  ("test",)),
    (re.compile(r"test_|_test\."),                 ("test",)),
    (re.compile(r"(^|[/\\])bench"),                ("benchmark",)),
    (re.compile(r"readme", re.I),                  ("docs", "readme")),
    (re.compile(r"(^|[/\\])docs?[/\\]"),          ("docs",)),
    (re.compile(r"(^|[/\\])static[/\\]"),         ("ui", "frontend")),
    (re.compile(r"config|settings"),               ("config",)),
    (re.compile(r"requirements|pyproject|package\.json"), ("deps",)),
]

_EXT_TAGS = {
    ".py": ("python", "code"), ".js": ("javascript", "code"),
    ".ts": ("typescript", "code"), ".jsx": ("javascript", "code"),
    ".tsx": ("typescript", "code"), ".c": ("c", "code"),
    ".h": ("c", "code"), ".cpp": ("cpp", "code"), ".cc": ("cpp", "code"),
    ".hpp": ("cpp", "code"), ".rs": ("rust", "code"), ".go": ("go", "code"),
    ".java": ("java", "code"), ".rb": ("ruby", "code"),
    ".md": ("markdown", "notes"), ".txt": ("notes",),
    ".json": ("data", "config"), ".yaml": ("config",), ".yml": ("config",),
    ".toml": ("config",), ".csv": ("data",), ".sql": ("sql", "data"),
    ".html": ("ui", "frontend"), ".css": ("ui", "frontend"),
    ".sh": ("script",), ".bat": ("script",), ".ps1": ("script",),
}

#: Optional hook: given a path, return symbol names. Wired to the graph by
#: `set_symbol_provider`, left unset in tests and when no graph is built. Kept
#: injectable so tag derivation never hard-depends on an index that may not
#: exist yet — a missing graph degrades the tags, it does not break resolution.
_symbol_provider: Optional[Callable[[str], List[str]]] = None

#: path -> (mtime, tags). Tags are derived once per file version: the same file
#: is touched many times per session and the derivation is pure.
_TAG_CACHE: Dict[str, Tuple[float, Tuple[str, ...]]] = {}
_TAG_LOCK = threading.Lock()


def set_symbol_provider(fn: Optional[Callable[[str], List[str]]]) -> None:
    global _symbol_provider
    _symbol_provider = fn


def _stem_tokens(stem: str) -> List[str]:
    parts = re.split(r"[^A-Za-z0-9]+", stem)
    out = []
    for p in parts:
        if not p or p.isdigit() or len(p) < 3:
            continue
        # camelCase / PascalCase -> words
        for w in re.findall(r"[A-Z]?[a-z]{2,}|[A-Z]{2,}", p) or [p]:
            out.append(w.lower())
    return out


def tags_for(path: str, use_symbols: bool = True) -> Tuple[str, ...]:
    """Cheap, cached tags for a path: directory, filename, extension, symbols.

    Path-derived first because it is free and needs no index. Symbols are
    consulted only when a provider is wired AND the path tags are thin — the
    point of tags is to bridge the user's word to the file, and for
    `logs/perf-*.md` the path already does that.
    """
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = 0.0
    with _TAG_LOCK:
        hit = _TAG_CACHE.get(path)
        if hit and hit[0] == mtime:
            return hit[1]

    norm = path.replace("\\", "/")
    tags: List[str] = []
    for pattern, extra in _PATH_TAGS:
        if pattern.search(norm):
            tags.extend(extra)

    stem, ext = os.path.splitext(os.path.basename(norm))
    tags.extend(_EXT_TAGS.get(ext.lower(), ()))
    tags.extend(_stem_tokens(stem))

    parent = os.path.basename(os.path.dirname(norm))
    if parent and parent not in (".", ""):
        tags.extend(_stem_tokens(parent))

    if use_symbols and _symbol_provider and len(set(tags)) < 4:
        try:
            for name in (_symbol_provider(path) or [])[:6]:
                tags.extend(_stem_tokens(str(name)))
        except Exception as e:
            logger.debug(f"Symbol tags unavailable for {path}: {e}")

    # de-duplicate, keep first-seen order (most specific patterns run first)
    seen, ordered = set(), []
    for t in tags:
        if t and t not in seen:
            seen.add(t)
            ordered.append(t)
    result = tuple(ordered[:8])
    with _TAG_LOCK:
        if len(_TAG_CACHE) > 1000:
            _TAG_CACHE.clear()
        _TAG_CACHE[path] = (mtime, result)
    return result


# --------------------------------------------------------------------------- #
# The store
# --------------------------------------------------------------------------- #

@dataclass
class Entry:
    path: str
    action: str = READ
    last_touched_turn: int = 0
    summary: str = ""
    tags: Tuple[str, ...] = field(default_factory=tuple)
    touches: int = 1

    @property
    def name(self) -> str:
        return os.path.basename(self.path) or self.path


_STORE: Dict[str, Dict[str, Entry]] = {}
_LOCK = threading.RLock()

#: Noise that would otherwise crowd out the entries that matter.
_IGNORE = re.compile(
    r"(^|[/\\])(\.git|\.venv|node_modules|__pycache__|\.pytest_cache|"
    r"site-packages|\.aeve)([/\\]|$)")


def note(path: str, action: str = READ, turn: Optional[int] = None,
         conversation_id: Optional[str] = None, summary: str = "",
         max_entries: int = MAX_ENTRIES) -> None:
    """Record that `path` was touched. Best-effort; never raises.

    Called from tool dispatch, so it must be cheap and it must not be able to
    fail a tool call. Everything here is a dict write plus a bounded sort.
    """
    try:
        if not path:
            return
        ctx = _BOUND.get()
        cid = conversation_id or (ctx[0] if ctx else "default")
        t = turn if turn is not None else (ctx[1] if ctx else 0)

        real = os.path.abspath(path)
        if _IGNORE.search(real.replace("\\", "/")):
            return

        with _LOCK:
            convo = _STORE.setdefault(cid, {})
            existing = convo.get(real)
            if existing:
                existing.last_touched_turn = max(existing.last_touched_turn, int(t))
                existing.touches += 1
                # A write outranks a read: what the user changed is likelier to
                # be what they mean by "it" than what was merely looked at.
                if action == WRITE or existing.action == RUN:
                    existing.action = action if action == WRITE else existing.action
                if summary:
                    existing.summary = summary
            else:
                convo[real] = Entry(path=real, action=action,
                                    last_touched_turn=int(t),
                                    summary=summary, tags=tags_for(real))
            if len(convo) > max_entries:
                # Drop the least recently touched, breaking ties on touch count
                # so a file returned to repeatedly outlives a one-off glance.
                for e in sorted(convo.values(),
                                key=lambda x: (x.last_touched_turn, x.touches)
                                )[:len(convo) - max_entries]:
                    convo.pop(e.path, None)
    except Exception as e:                            # pragma: no cover
        logger.debug(f"active_set.note skipped for {path!r}: {e}")


def entries(conversation_id: Optional[str] = None,
            max_entries: int = MAX_ENTRIES) -> List[Entry]:
    """Most-recently-touched first."""
    ctx = _BOUND.get()
    cid = conversation_id or (ctx[0] if ctx else "default")
    with _LOCK:
        convo = list(_STORE.get(cid, {}).values())
    convo.sort(key=lambda e: (e.last_touched_turn, e.touches, e.path), reverse=True)
    return convo[:max_entries]


def reset(conversation_id: Optional[str] = None) -> None:
    """Forget a conversation (new chat, or /clear)."""
    with _LOCK:
        if conversation_id is None:
            _STORE.clear()
        else:
            _STORE.pop(conversation_id, None)


def _age_label(entry_turn: int, turn: int) -> str:
    delta = max(0, turn - entry_turn)
    if delta <= 0:
        return "this turn"
    if delta == 1:
        return "last turn"
    return f"{delta} turns ago"


def render_block(conversation_id: Optional[str] = None, turn: int = 0,
                 max_entries: int = MAX_ENTRIES, window: int = WINDOW,
                 max_chars: int = MAX_BLOCK_CHARS) -> str:
    """The compact block injected near the user's message.

    **Must be appended at the END of the message list.** Its content changes
    every turn because recency changes, so anywhere inside the cached prefix it
    would invalidate the cache on every single turn and re-bill the whole
    conversation — the opposite of what a small block is for. Aeve's
    cache_manager anchors its rolling breakpoint at `len(messages) - 2`, so the
    final message is always outside the prefix; that is where this belongs.

    Returns "" when there is nothing to ground against, so a first turn adds
    literally nothing.
    """
    items = entries(conversation_id, max_entries)
    if not items:
        return ""

    while True:
        lines = ["<active_set>",
                 "Things touched in this session, most recent first. Use these to "
                 "resolve vague references (\"it\", \"that file\", \"the timelog\").",
                 ""]
        recent_cut = turn - window
        faded = False
        for e in items:
            if e.last_touched_turn <= recent_cut and not faded:
                faded = True
                lines.append("--- older (still valid, lower priority) ---")
            tags = ",".join(e.tags[:4])
            row = f"- {e.name} ({e.path}) — {e.action}, {_age_label(e.last_touched_turn, turn)}"
            if tags:
                row += f" [{tags}]"
            if e.summary:
                row += f" — {e.summary[:80]}"
            lines.append(row)
        lines.append("</active_set>")

        block = "\n".join(lines)
        if len(block) > max_chars and len(items) > 1:
            items.pop()
        else:
            break
    return block


#: The instruction that turns the block above into behaviour. Kept next to the
#: renderer so the two cannot drift: a block with no policy gets ignored, and a
#: policy with no block invents paths.
GROUNDING_RULES = """\
Resolving vague references:
- "it", "that", "this file", "the log" etc. refer to something in <active_set>.
  Rank by recency first, then by tag match against the user's words.
- EXACTLY ONE plausible match: act on it and state the assumption in one short
  clause ("editing chess.py, from your last message"). Do NOT ask.
- TWO OR MORE plausible matches, or an ambiguous reference for a destructive
  action: call `ask_user` with lettered options, each carrying its reason —
  path, recency and tag. For example:
    a) chess.py — edited last turn
    b) board.py — read 3 turns ago
    c) logs/perf-2026-08-18.md — the timing report
  Ask once, with the options; never ask an open "which file?".
- NOTHING matches: say so and ask for the path, rather than inventing one.
- The list holds PATHS, not contents. Always read the file before editing it —
  it may have changed since it was touched.\
"""


def attach_symbol_provider() -> None:
    """Wire tag derivation to the symbol graph — but only if it is already built.

    `executor._graph()` builds the index on first call, which is far too much
    work to trigger from tag derivation: the whole point of path-derived tags is
    that they cost nothing. So this reads the module's cached store and returns
    nothing when there isn't one. If some other feature builds the graph later
    in the session, the next file touched picks up symbol tags for free.
    """
    def provider(path: str) -> List[str]:
        try:
            from thinking import executor
            store = getattr(executor, "_GRAPH_STORE", None)
            if store is None:
                return []
            # nodes_in -> (id, name, qname, kind, parent_id); name is r[1]
            return [r[1] for r in (store.nodes_in(path) or [])][:6]
        except Exception:
            return []

    set_symbol_provider(provider)
