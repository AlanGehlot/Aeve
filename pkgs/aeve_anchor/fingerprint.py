import hashlib
import os
import time
import tempfile
from typing import Literal

from aeve_anchor.markers import MarkerInfo
from aeve_anchor.resolver import resolve

def compute_fingerprint(marker_info: MarkerInfo) -> str:
    """
    SHA-256 of marker_info.content_snapshot.
    """
    return hashlib.sha256(marker_info.content_snapshot.encode('utf-8')).hexdigest()

def apply_edit_with_lock(
    file_path: str,
    language: str,
    marker_id: str,
    new_code: str,
    expected_fingerprint: str,
) -> Literal["applied", "conflict"]:
    """
    1. Acquire atomic cross-process file lock.
    2. Re-resolve fresh.
    3. Check fingerprint.
    4. If match -> atomic write (replace unit_start_line to unit_end_line).
    5. Release lock.
    """
    real_path = os.path.realpath(file_path)
    lock_path = real_path + ".lock"
    
    # Acquire lock with a 10s timeout
    acquired = False
    for _ in range(100):
        try:
            # os.O_CREAT | os.O_EXCL ensures atomic creation across processes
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
        return "conflict"
        
    try:
        result = resolve(real_path, marker_id, language)
        if result.status != "found" or result.marker_info is None:
            return "conflict"
            
        current_fingerprint = compute_fingerprint(result.marker_info)
        if current_fingerprint != expected_fingerprint:
            return "conflict"
        
        # Open with newline='' to preserve original CRLF/LF line endings
        with open(real_path, 'r', encoding='utf-8', newline='') as f:
            lines = f.readlines()
            
        # 0-indexed slicing
        start_idx = result.marker_info.unit_start_line - 1
        end_idx = result.marker_info.unit_end_line
        
        new_lines = new_code.splitlines(keepends=True)
        if new_lines and not new_lines[-1].endswith('\n') and not new_lines[-1].endswith('\r\n'):
            # Inherit ending style from the file if possible, else default to \n
            ending = '\r\n' if lines and lines[0].endswith('\r\n') else '\n'
            new_lines[-1] += ending
            
        lines[start_idx:end_idx] = new_lines
        
        dir_name = os.path.dirname(real_path)
        
        tmp_path = None
        # Use NamedTemporaryFile to ensure safe context manager creation
        with tempfile.NamedTemporaryFile(mode='w', dir=dir_name, delete=False, encoding='utf-8', newline='') as f:
            tmp_path = f.name
            f.writelines(lines)
            
        # Retry loop for Windows WinError 5 (Access is denied during concurrent replacements)
        for attempt in range(10):
            try:
                os.replace(tmp_path, real_path)
                break
            except PermissionError:
                time.sleep(0.05 * (2 ** attempt))
        else:
            os.replace(tmp_path, real_path)
            
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
                
    finally:
        try:
            os.remove(lock_path)
        except OSError:
            pass
        
    return "applied"
