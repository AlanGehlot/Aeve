from typing import Callable, Literal, List, Optional
from dataclasses import dataclass

from aeve_anchor.markers import MarkerInfo, MARKER_REGEX, insert_markers, list_all_addressable_units
from aeve_anchor.resolver import resolve
from aeve_anchor.fingerprint import compute_fingerprint, apply_edit_with_lock
from aeve_anchor.fuzzy_fallback import resolve_fuzzy, FuzzyResult
from aeve_anchor.symbol_table import SymbolTable

@dataclass
class EditResult:
    status: Literal["applied", "failed"]
    reason: Optional[str] = None
    details: Optional[List[MarkerInfo]] = None

def apply_edit(
    file_path: str,
    language: str,
    marker_id: str,
    new_code: str,
    last_known_content: str,
    confirm_callback: Callable[[FuzzyResult], bool],
) -> EditResult:
    
    from aeve_anchor.markers import _get_parser
    try:
        with open(file_path, 'r', encoding='utf-8') as f:
            current_content = f.read()
        parser = _get_parser(language)
        tree = parser.parse(current_content.encode('utf-8'))
        
        if tree.root_node.has_error:
            # Broken AST: the file has syntax errors and cannot be parsed into a
            # valid tree. Refuse rather than fall open to unguarded whole-file
            # patching, which would bypass the AST safety guard on exactly the
            # files it exists to protect (A10).
            return EditResult(
                status="failed",
                reason=f"Refusing to edit {file_path}: it could not be parsed for a scoped edit (parse/encoding error); fix the file or edit it manually.",
            )
    except UnicodeDecodeError:
        # The file could not be decoded as UTF-8 (a decode/parse failure, not a
        # missing parser). Refuse rather than fall open to unguarded whole-file
        # patching (A10).
        return EditResult(
            status="failed",
            reason=f"Refusing to edit {file_path}: it could not be parsed for a scoped edit (parse/encoding error); fix the file or edit it manually.",
        )
    except ValueError:
        # Language not natively supported by bundled Tree-sitter wheels
        from thinking.patch_tool import apply_patch
        import logging
        logging.getLogger(__name__).info(f"Bypassing AST for {language} due to missing parser. Using generic patch.")
        
        patch_result = apply_patch(file_path, last_known_content, new_code)
        if "Error:" in patch_result or "failed" in patch_result.lower():
            return EditResult(status="failed", reason=f"unsupported_language_and_patch_failed: {patch_result}")
        return EditResult(status="applied")
        
    result = resolve(file_path, marker_id, language)
    
    if result.status == "found":
        assert result.marker_info is not None
        fingerprint = compute_fingerprint(result.marker_info)
        outcome = apply_edit_with_lock(file_path, language, marker_id, new_code, fingerprint)
        
        if outcome == "conflict":
            return EditResult(status="failed", reason="fingerprint_conflict_file_changed")
            
        return EditResult(status="applied")
        
    if result.status == "not_found":
        with open(file_path, 'r', encoding='utf-8') as f:
            source = f.read()
            
        all_units = list_all_addressable_units(source, language)
        
        # We don't filter candidates by a brittle line-number radius anymore.
        # Instead, we pass all addressable units to the fuzzy structural matcher,
        # which easily handles renamed functions or functions that moved by 1000 lines.
        fuzzy = resolve_fuzzy(last_known_content, all_units)
        
        if fuzzy.status == "no_match":
            return EditResult(status="failed", reason="symbol_not_found")
            
        if fuzzy.status == "needs_confirmation":
            assert fuzzy.suggested_match is not None
            confirmed = confirm_callback(fuzzy)
            if not confirmed:
                return EditResult(
                    status="failed", 
                    reason="needs_confirmation", 
                    details=[fuzzy.suggested_match]
                )
                
            # Virtual Anchoring: Directly apply edit to the confirmed fuzzy match boundaries
            with open(file_path, 'r', encoding='utf-8') as f:
                lines = f.readlines()
                
            start_idx = fuzzy.suggested_match.unit_start_line - 1
            end_idx = fuzzy.suggested_match.unit_end_line
            
            new_lines = new_code.splitlines(keepends=True)
            if new_lines and not new_lines[-1].endswith('\n'):
                new_lines[-1] += '\n'
                
            lines[start_idx:end_idx] = new_lines
            
            import os, tempfile, time
            dir_name = os.path.dirname(os.path.abspath(file_path))
            fd, tmp_path = tempfile.mkstemp(dir=dir_name, text=True)
            
            try:
                with os.fdopen(fd, 'w', encoding='utf-8') as f:
                    f.writelines(lines)
                    
                # Exponential backoff for robust Windows file lock handling
                for attempt in range(10):
                    try:
                        os.replace(tmp_path, file_path)
                        break
                    except PermissionError:
                        time.sleep(0.05 * (2 ** attempt))
                else:
                    os.replace(tmp_path, file_path)
            except Exception as e:
                if os.path.exists(tmp_path):
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
                raise e
                
            return EditResult(status="applied")
            
    if result.status == "ambiguous":
        return EditResult(status="failed", reason="duplicate_marker", details=result.candidates)
        
    return EditResult(status="failed", reason="unknown")
