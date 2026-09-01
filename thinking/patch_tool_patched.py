import os
import difflib
import tempfile
import time
from memory.logger import get_logger

logger = get_logger(__name__)

def apply_patch(file_path: str, search_block: str, replace_block: str) -> str:
    """
    Applies a SEARCH/REPLACE block to a file. 
    Optimized for O(N) linear sub-array matching with atomic file writes.
    """
    if not os.path.exists(file_path):
        return f"Error: File {file_path} not found."
        
    lock_path = file_path + ".lock"
    acquired = False
    for _ in range(100):
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_RDWR)
            os.close(fd)
            acquired = True
            break
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(lock_path) > 5.0:
                    try:
                        os.remove(lock_path)
                    except OSError:
                        pass
            except OSError:
                pass
            time.sleep(0.1)
            
    if not acquired:
        return "Error: Could not acquire file lock for patching."
        
    try:
        with open(file_path, 'r', encoding='utf-8', newline='') as f:
            content = f.read()
            
        ending = '\r\n' if '\r\n' in content else '\n'
        search_block_norm = search_block.replace('\r\n', '\n')
            
        content_norm = content.replace('\r\n', '\n')
            
        # Attempt 1: Exact string match
        if search_block_norm in content_norm:
            if content_norm.count(search_block_norm) > 1 or content.count(search_block) > 1:
                return "Error: Ambiguous exact match. The search block appears multiple times."

            # For precise replacement preserving original line endings where possible
            if search_block in content:
                new_content = content.replace(search_block, replace_block, 1)
            else:
                # Fallback to normalized ΓÇö then RESTORE the file's dominant line
                # ending. This path used to write the LF-normalised text back
                # verbatim, so the first edit to a CRLF file silently rewrote
                # every line ending in it and produced a whole-file diff.
                new_content = content_norm.replace(search_block_norm, replace_block.replace('\r\n', '\n'), 1)
                if ending == '\r\n':
                    new_content = new_content.replace('\n', '\r\n')

            _atomic_write(file_path, new_content)
            return f"Successfully patched {file_path} (Exact string match)."
            
        content_lines = content.replace('\r\n', '\n').split('\n')
        search_lines = search_block_norm.split('\n')
        search_len = len(search_lines)
        
        # Attempt 2: O(N) Jaccard line-hash filtering before difflib
        search_hashes = set(hash(line.strip()) for line in search_lines if line.strip())
        if not search_hashes:
            return "Error: search_block is empty or whitespace."
            
        candidates = []
        # Scan via linear sliding window
        for i in range(len(content_lines) - search_len + 2):
            for window_offset in [-1, 0, 1]:
                window_size = search_len + window_offset
                if window_size <= 0: continue
                
                j = i + window_size
                if j > len(content_lines): continue
                
                window_hashes = set(hash(line.strip()) for line in content_lines[i:j] if line.strip())
                
                # Fast Jaccard similarity approximation
                intersection = len(search_hashes.intersection(window_hashes))
                union = len(search_hashes.union(window_hashes))
                
                if union > 0 and (intersection / union) > 0.5:  # Fast heuristic filter
                    window_str = '\n'.join(content_lines[i:j])
                    ratio = difflib.SequenceMatcher(None, search_block_norm, window_str).ratio()
                    if ratio > 0.8:
                        candidates.append((ratio, i, j))
                        
        if not candidates:
            return f"Error: Could not find matching SEARCH block in {file_path} (Similarity fell below 0.80 or Jaccard filter missed)."
            
        # Filter overlapping matches
        unique_matches = []
        for match in sorted(candidates, key=lambda x: x[0], reverse=True):
            ratio, i, j = match
            overlap = any(max(i, ui) <= min(j, uj) for _, ui, uj in unique_matches)
            if not overlap:
                unique_matches.append(match)
    
        if len(unique_matches) > 1:
            logger.warning(f"Fuzzy match uniqueness failure on {file_path}: Found {len(unique_matches)} ambiguous blocks.")
            return f"Error: Found {len(unique_matches)} ambiguous blocks matching your search_block > 0.80 similarity. Please provide a larger or more specific search_block."

        best_ratio, best_start, best_end = unique_matches[0]

        # Wrong-block guard: a typo'd SEARCH can score below 0.8 on the block
        # the model MEANT and above 0.8 on a *different*, similar-looking
        # function ΓÇö and the old code would then silently rewrite that other
        # function. If the SEARCH block names any definitions (def/class/fn),
        # the matched window must contain at least one of those names, or the
        # match is refused as scope-mismatched rather than applied.
        anchors = _anchor_names(search_block_norm)
        if anchors:
            window_str = '\n'.join(content_lines[best_start:best_end])
            if not any(a in window_str for a in anchors):
                return (f"Error: The closest fuzzy match ({best_ratio:.2f} similar) does "
                        f"not contain {'/'.join(sorted(anchors))}, which your search_block "
                        f"names ΓÇö refusing to edit what looks like a different block. "
                        f"Re-read the region and retry with an exact SEARCH block.")

        replace_lines = replace_block.replace('\r\n', '\n').split('\n')
        new_lines = content_lines[:best_start] + replace_lines + content_lines[best_end:]
        
        _atomic_write(file_path, ending.join(new_lines))
        logger.info(f"Applied fuzzy patch to {file_path} with similarity {best_ratio:.2f}")
        return f"Successfully patched {file_path} (Fuzzy match, similarity: {best_ratio:.2f})."
    finally:
        try:
            os.remove(lock_path)
        except OSError:
            pass

import re as _re

_ANCHOR_RE = _re.compile(r"^\s*(?:async\s+)?(?:def|class|function|fn|func)\s+([A-Za-z_]\w*)",
                         _re.MULTILINE)


def _anchor_names(text: str) -> set:
    """Definition names a SEARCH block claims to be editing."""
    return set(_ANCHOR_RE.findall(text or ""))


def _atomic_write(file_path: str, content: str):
    """Atomic replace that keeps mode/owner, follows symlinks, and fsyncs.

    Shared with line_journal and write_file via aeve_anchor.fswrite ΓÇö the old
    per-module copy reset every edited file to 0600, replaced symlinks with
    regular files, and never fsynced (E-M1/E-M2/E-M3).
    """
    from aeve_anchor.fswrite import replace_file_content
    replace_file_content(file_path, content)
                # Fast Jaccard similarity approximation
                intersection = len(search_hashes.intersection(window_hashes))
                union = len(search_hashes.union(window_hashes))
                
                if union > 0 and (intersection / union) > 0.5:  # Fast heuristic filter
                    window_str = '\n'.join(content_lines[i:j])
                    ratio = difflib.SequenceMatcher(None, search_block_norm, window_str).ratio()
                    if ratio > 0.8:
                        candidates.append((ratio, i, j))
                        
        if not candidates:
            return f"Error: Could not find matching SEARCH block in {file_path} (Similarity fell below 0.80 or Jaccard filter missed)."
            
        # Filter overlapping matches
        unique_matches = []
        for match in sorted(candidates, key=lambda x: x[0], reverse=True):
            ratio, i, j = match
            overlap = any(max(i, ui) <= min(j, uj) for _, ui, uj in unique_matches)
            if not overlap:
                unique_matches.append(match)
    
        if len(unique_matches) > 1:
            logger.warning(f"Fuzzy match uniqueness failure on {file_path}: Found {len(unique_matches)} ambiguous blocks.")
            return f"Error: Found {len(unique_matches)} ambiguous blocks matching your search_block > 0.80 similarity. Please provide a larger or more specific search_block."

        best_ratio, best_start, best_end = unique_matches[0]

        # Wrong-block guard: a typo'd SEARCH can score below 0.8 on the block
        # the model MEANT and above 0.8 on a *different*, similar-looking
        # function — and the old code would then silently rewrite that other
        # function. If the SEARCH block names any definitions (def/class/fn),
        # the matched window must contain at least one of those names, or the
        # match is refused as scope-mismatched rather than applied.
        anchors = _anchor_names(search_block_norm)
        if anchors:
            window_str = '\n'.join(content_lines[best_start:best_end])
            if not any(a in window_str for a in anchors):
                return (f"Error: The closest fuzzy match ({best_ratio:.2f} similar) does "
                        f"not contain {'/'.join(sorted(anchors))}, which your search_block "
                        f"names — refusing to edit what looks like a different block. "
                        f"Re-read the region and retry with an exact SEARCH block.")

        replace_lines = replace_block.replace('\r\n', '\n').split('\n')
        new_lines = content_lines[:best_start] + replace_lines + content_lines[best_end:]
        
        _atomic_write(file_path, ending.join(new_lines))
        logger.info(f"Applied fuzzy patch to {file_path} with similarity {best_ratio:.2f}")
        return f"Successfully patched {file_path} (Fuzzy match, similarity: {best_ratio:.2f})."
    finally:
        try:
            os.remove(lock_path)
        except OSError:
            pass

import re as _re

_ANCHOR_RE = _re.compile(r"^\s*(?:async\s+)?(?:def|class|function|fn|func)\s+([A-Za-z_]\w*)",
                         _re.MULTILINE)


def _anchor_names(text: str) -> set:
    """Definition names a SEARCH block claims to be editing."""
    return set(_ANCHOR_RE.findall(text or ""))


def _atomic_write(file_path: str, content: str):
    """Atomic replace that keeps mode/owner, follows symlinks, and fsyncs.

    Shared with line_journal and write_file via aeve_anchor.fswrite — the old
    per-module copy reset every edited file to 0600, replaced symlinks with
    regular files, and never fsynced (E-M1/E-M2/E-M3).
    """
    from aeve_anchor.fswrite import replace_file_content
    replace_file_content(file_path, content)
