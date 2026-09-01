"""
Stable batch coordinates.

Problem: batch N means "lines (N-1)*50 .. N*50 of the file RIGHT NOW". After an
edit changes the line count, every batch number below the edit shifts, so a
batch label the model was shown three turns ago now points somewhere else.
Re-reading fixes it only if the model bothers to re-read, and a stale batch
never fails loudly - it just silently addresses the wrong code.

Fix: the model always works in STABLE coordinates - the line numbering as of the
first read of that file. We keep a journal of (line, delta) per edit and
translate stable -> current at edit time. Batch labels the model saw at turn 2
stay valid at turn 20, with no re-read.

This is the same guarantee the AST-marker design was after, but it also covers
regions that have no symbol: module-level code, imports, config blocks, and
files no parser can handle.
"""
from typing import Dict, List, Tuple
import re

BATCH = 50


class LineJournal:
    def __init__(self):
        # file_key -> list of (stable_line_where_edit_started, delta_lines)
        self._edits: Dict[str, List[Tuple[int, int]]] = {}

    def record_edit(self, file_key: str, stable_start_line: int,
                    old_line_count: int, new_line_count: int) -> None:
        """Call after every successful edit. Lines are STABLE coordinates."""
        delta = new_line_count - old_line_count
        if delta:
            self._edits.setdefault(file_key, []).append((stable_start_line, delta))

    def drift_before(self, file_key: str, stable_line: int) -> int:
        """Net lines added/removed above this point since the first read."""
        return sum(d for pos, d in self._edits.get(file_key, []) if pos < stable_line)

    def stable_to_current(self, file_key: str, stable_line: int) -> int:
        return stable_line + self.drift_before(file_key, stable_line)

    def batch_to_current_slice(self, file_key: str, batches: List[int]) -> Tuple[int, int]:
        """
        Stable batch numbers -> current 0-indexed [start, end) line slice.

        `drift_before(stable_end + 1)` already includes every edit INSIDE the
        window (their positions are <= stable_end), so the end is shifted by
        both the drift above the window and the growth within it. A previous
        version added the inner growth AGAIN on top of that, so after an edit
        that grew batch N by k lines, re-slicing batch N returned a window
        covering the first k lines of batch N+1 — and a SEARCH block that only
        matched in that leaked region was silently applied to code the model
        never scoped to. The leak compounded with every growth edit (H-7/E-1).
        """
        stable_start = (min(batches) - 1) * BATCH
        stable_end = max(batches) * BATCH
        start = stable_start + self.drift_before(file_key, stable_start + 1)
        end = stable_end + self.drift_before(file_key, stable_end + 1)
        return max(0, start), max(0, end)

    def current_to_stable(self, file_key: str, current_line: int) -> int:
        """
        Map a CURRENT 1-indexed line back to its stable coordinate.

        stable_to_current is `s + drift_before(s)`, a step function that is
        linear (slope 1) between edit positions; invert it by walking the
        recorded edits in stable order and finding the segment the current
        line falls in. A line inside a region that a deletion removed has no
        stable preimage; it is clamped to the deletion point, which preserves
        the above/below partition later translations depend on.
        """
        edits = sorted(self._edits.get(file_key, []))
        cum = 0
        prev_pos = 0
        for pos, delta in edits:
            candidate = current_line - cum       # stable s valid in (prev_pos, pos]
            if prev_pos < candidate <= pos:
                return candidate
            cum += delta
            prev_pos = pos
        candidate = current_line - cum
        if candidate > prev_pos:
            return candidate
        return max(1, prev_pos + 1)              # inside a deleted region: clamp

    def reset(self, file_key: str = None):
        if file_key is None:
            self._edits.clear()
        else:
            self._edits.pop(file_key, None)


# ---------------------------------------------------------------------------
# Whitespace-flexible matching.
#
# Ported from aider's editblock_coder (perfect_replace /
# match_but_for_leading_whitespace / replace_part_with_missing_leading_whitespace).
# Models get indentation wrong constantly and uniformly - they either drop all
# leading whitespace or keep only part of it - so a literal `in` test misses
# edits that are perfectly well specified.
#
# Two deliberate differences from aider:
#   1. the search is confined to the stable batch window, not the whole file
#   2. we collect EVERY match and refuse when there is more than one, instead of
#      silently taking the first. That is the whole point of scoping: aider
#      edits the wrong function ~37% of the time when an anchor is ambiguous.
# ---------------------------------------------------------------------------

def _match_but_for_leading_whitespace(whole_lines, part_lines):
    """If these differ only by a single uniform indent, return that indent."""
    num = len(whole_lines)
    if not all(whole_lines[i].lstrip() == part_lines[i].lstrip() for i in range(num)):
        return None
    add = set(
        whole_lines[i][: len(whole_lines[i]) - len(part_lines[i])]
        for i in range(num)
        if whole_lines[i].strip()
    )
    if len(add) != 1:
        return None
    return add.pop()


def _find_matches(whole_lines, part_lines, replace_lines):
    """
    All match positions in the window.
    Returns (hits, part_lines, replace_lines) where each hit is
    (index, added_indent). Perfect matches are preferred; whitespace-flexible
    matching is only consulted when there are no perfect ones.
    """
    n = len(part_lines)
    if n == 0 or n > len(whole_lines):
        return [], part_lines, replace_lines

    part_tup = tuple(part_lines)
    perfect = [i for i in range(len(whole_lines) - n + 1)
               if tuple(whole_lines[i:i + n]) == part_tup]
    if perfect:
        return [(i, "") for i in perfect], part_lines, replace_lines

    # Outdent part and replace by the largest amount common to both, exactly as
    # aider does, then look for a uniform re-indent.
    leading = ([len(p) - len(p.lstrip()) for p in part_lines if p.strip()] +
               [len(p) - len(p.lstrip()) for p in replace_lines if p.strip()])
    if leading and min(leading):
        k = min(leading)
        part_lines = [p[k:] if p.strip() else p for p in part_lines]
        replace_lines = [p[k:] if p.strip() else p for p in replace_lines]

    n = len(part_lines)
    hits = []
    for i in range(len(whole_lines) - n + 1):
        add = _match_but_for_leading_whitespace(whole_lines[i:i + n], part_lines)
        if add is not None:
            hits.append((i, add))
    return hits, part_lines, replace_lines


_DOTS_RE = re.compile(r"(^\s*\.\.\.\n)", re.MULTILINE | re.DOTALL)


def _try_dotdotdots(whole, part, replace):
    """
    Ported from aider's try_dotdotdots, scoped to the window.
    Blocks may elide unchanged code with a bare '...' line; each piece between
    the dots must match exactly once. Returns None when the block has no dots.
    """
    part_pieces = re.split(_DOTS_RE, part)
    replace_pieces = re.split(_DOTS_RE, replace)
    if len(part_pieces) != len(replace_pieces):
        raise ValueError("Unpaired ... in SEARCH/REPLACE block")
    if len(part_pieces) == 1:
        return None
    if not all(part_pieces[i] == replace_pieces[i] for i in range(1, len(part_pieces), 2)):
        raise ValueError("Unmatched ... in SEARCH/REPLACE block")

    part_pieces = [part_pieces[i] for i in range(0, len(part_pieces), 2)]
    replace_pieces = [replace_pieces[i] for i in range(0, len(replace_pieces), 2)]

    for p, r in zip(part_pieces, replace_pieces):
        if not p and not r:
            continue
        if not p and r:
            if not whole.endswith("\n"):
                whole += "\n"
            whole += r
            continue
        cnt = whole.count(p)
        if cnt == 0:
            raise ValueError("A ... piece was not found in the specified batches.")
        if cnt > 1:
            raise ValueError("A ... piece is ambiguous within the specified batches.")
        whole = whole.replace(p, r, 1)
    return whole


def _commit(path, lines, start, end, new_chunk, crlf, journal, file_key, batches,
            stable_edit_line=None):
    """Restore line endings, splice, write atomically, record drift.

    Writes through fswrite so the edited file keeps its mode/owner, symlinks
    are followed to their target, and the data is fsynced before the swap.

    `stable_edit_line` is the STABLE 1-indexed line where the replaced region
    begins. Drift used to be recorded at the batch start regardless of where in
    the batch the edit landed, so a later translation for a line between the
    batch start and the real edit point wrongly included this edit's delta.
    Callers that know the hit position pass it; the dots path (which can touch
    several places in the window) falls back to the batch start.
    """
    from aeve_anchor.fswrite import replace_file_lines
    if crlf:
        new_chunk = new_chunk.replace("\r\n", "\n").replace("\n", "\r\n")
    new_lines = new_chunk.splitlines(keepends=True)
    old_count, new_count = len(lines[start:end]), len(new_lines)
    lines[start:end] = new_lines

    replace_file_lines(path, lines)

    if journal is not None:
        if stable_edit_line is None:
            stable_edit_line = (min(batches) - 1) * BATCH + 1
        journal.record_edit(file_key, stable_edit_line, old_count, new_count)
    return "applied", None


def locate(path: str, search: str, journal: "LineJournal" = None,
           file_key: str = None) -> List[int]:
    """Stable batch numbers where `search` actually occurs, whole file.

    Diagnostic only — it never edits. It exists because "SEARCH block not found
    in the specified batches" is a dead end for the model: it says where the
    block is NOT. Knowing it is in batch 7 turns a failed edit into a corrected
    one on the next step, instead of an escalation to a whole-file fuzzy search
    that abandons scoping altogether.
    """
    file_key = file_key or path
    try:
        with open(path, "r", encoding="utf-8", newline="") as f:
            whole = f.read()
    except (OSError, UnicodeDecodeError):
        return []
    whole_lines = whole.replace("\r\n", "\n").splitlines(keepends=True)
    search_n = search.replace("\r\n", "\n")
    if search_n and not search_n.endswith("\n"):
        search_n += "\n"
    part_lines = search_n.splitlines(keepends=True)
    hits, _, _ = _find_matches(whole_lines, part_lines, part_lines)

    out = []
    for i, _add in hits:
        current_line = i + 1                       # 1-indexed, current coords
        stable = (journal.current_to_stable(file_key, current_line)
                  if journal is not None else current_line)
        batch = (stable - 1) // BATCH + 1
        if batch not in out:
            out.append(batch)
    return sorted(out)


def apply_batched_edit(path: str, batches: List[int], search: str, replace: str,
                       journal: "LineJournal" = None, file_key: str = None,
                       widen: int = 0):
    """
    aeve_edit_cli's logic, resolving stable batch numbers through the journal,
    with aider's whitespace-flexible matching confined to the window.
    Returns (status, reason).

    `widen` grows the window by that many batches on each side. The caller uses
    it for one bounded retry, because the commonest real failure is an
    off-by-one batch label rather than a wrong SEARCH block — and widening by a
    known amount, still refusing on ambiguity, keeps the guarantee that made
    this layer worth having. It is NOT the same as falling back to a whole-file
    search, which answers a different question than the one the model asked.
    """
    import os, tempfile
    if not batches or any(not isinstance(b, int) or b < 1 for b in batches):
        return "failed", "batches must be a non-empty list of positive integers"
    file_key = file_key or path
    with open(path, "r", encoding="utf-8", newline="") as f:
        lines = f.readlines()

    if widen:
        lo = max(1, min(batches) - widen)
        batches = list(range(lo, max(batches) + widen + 1))

    if journal is not None:
        start, end = journal.batch_to_current_slice(file_key, batches)
    else:
        start, end = (min(batches) - 1) * BATCH, max(batches) * BATCH

    chunk = "".join(lines[start:end])
    crlf = "\r\n" in chunk
    chunk_n = chunk.replace("\r\n", "\n")
    search_n = search.replace("\r\n", "\n")
    replace_n = replace.replace("\r\n", "\n")

    # aider's prep(): blocks are compared line-wise with endings kept, so make
    # sure both sides terminate consistently.
    if search_n and not search_n.endswith("\n"):
        search_n += "\n"
    if replace_n and not replace_n.endswith("\n"):
        replace_n += "\n"

    whole_lines = chunk_n.splitlines(keepends=True)
    part_lines = search_n.splitlines(keepends=True)
    replace_lines = replace_n.splitlines(keepends=True)

    hits, part_lines, replace_lines = _find_matches(whole_lines, part_lines, replace_lines)

    # aider step 3: models sometimes prepend a spurious blank line (aider #25)
    if not hits and len(part_lines) > 2 and not part_lines[0].strip():
        hits, part_lines, replace_lines = _find_matches(
            whole_lines, part_lines[1:], replace_lines)

    # aider step 4: the block elides code with "..." lines
    if not hits:
        try:
            dotted = _try_dotdotdots(chunk_n, "".join(part_lines), "".join(replace_lines))
        except ValueError as e:
            return "failed", str(e)
        if dotted is not None:
            return _commit(path, lines, start, end, dotted, crlf,
                           journal, file_key, batches)

    if not hits:
        # Say where it IS, not only where it is not. Without this the model's
        # cheapest next move is to widen the search itself, which is how a
        # scoped editor turns into an unscoped one.
        elsewhere = locate(path, search, journal, file_key)
        elsewhere = [b for b in elsewhere if b not in batches]
        if elsewhere:
            listed = ", ".join(str(b) for b in elsewhere[:5])
            return "failed", (f"SEARCH block was not found in requested batch(es) "
                              f"{', '.join(str(b) for b in batches)}, but it does "
                              f"occur in batch(es) {listed}. Re-issue the edit "
                              f"with the correct batch number.")
        return "failed", ("SEARCH block not found in the specified batches, and "
                          "not found anywhere else in the file either — re-read "
                          "the region with aeve_read and copy the lines exactly.")
    if len(hits) > 1:
        return "failed", (f"SEARCH block matches {len(hits)} locations within the "
                          f"specified batches; narrow the batch range or extend "
                          f"the SEARCH block.")

    i, add = hits[0]
    out_replace = [add + r if r.strip() else r for r in replace_lines]
    new_window = whole_lines[:i] + out_replace + whole_lines[i + len(part_lines):]
    # Record drift where the edit actually landed, not at the batch start:
    # the hit begins at current line (start + i + 1), mapped back to stable
    # coordinates so translations for lines above it stay exact.
    stable_edit_line = None
    if journal is not None:
        stable_edit_line = journal.current_to_stable(file_key, start + i + 1)
    return _commit(path, lines, start, end, "".join(new_window), crlf,
                   journal, file_key, batches, stable_edit_line=stable_edit_line)
