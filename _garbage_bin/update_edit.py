import re
import pathlib

content = pathlib.Path(r'D:\Aeve\thinking\executor.py').read_text(encoding='utf-8')

new_aeve_edit = '''@register("aeve_edit", mutating=True)
async def _execute_aeve_edit(args: Dict[str, Any]) -> str:
    """Apply one or more edits. Relaxed mode: applies valid edits and skips invalid ones."""
    edits = args.get("edits")
    if not edits:
        edits = [args]  # Fallback to single-edit mode if "edits" array is missing
        
    prepared = []
    for index, edit in enumerate(edits, 1):
        if not isinstance(edit, dict):
            return f"Error: edit #{index} is not an object."
        value, error = _edit_args(edit)
        if error:
            return f"Error in edit #{index}: {error.removeprefix('Error: ')}"
        prepared.append((index, value))
        
    import os
    paths = list(set(p[1][0] for p in prepared))
    checkpoint_id = _checkpoint_paths("aeve_edit", paths)
    
    successes = []
    failures = []
    try:
        from aeve_anchor.line_journal import apply_batched_edit
        
        for index, (path, batches, search, replace) in prepared:
            status, reason = apply_batched_edit(
                path, batches, search, replace, journal=_line_journal(), file_key=path)
            if status != "applied":
                failures.append(f"Edit #{index} ({os.path.basename(path)} batches {batches}): {reason}")
            else:
                successes.append(f"Edit #{index} ({os.path.basename(path)} batches {batches})")
                note_file_written(path)
                
    except (OSError, UnicodeDecodeError) as e:
        return f"Error: aeve_edit failed reading/writing: {e}"
        
    _forget_symbol_cache()
    checkpoint_note = f" Checkpoint: {checkpoint_id}." if checkpoint_id else ""
    
    if not failures:
        return f"Successfully applied all {len(successes)} edits.{checkpoint_note}"
    
    result = []
    if successes:
        result.append(f"Applied {len(successes)} edits successfully.{checkpoint_note}")
    else:
        result.append(f"Error: All {len(failures)} edits failed.{checkpoint_note}")
        
    if failures:
        result.append("Failed edits:")
        for f in failures:
            result.append(" - " + f)
        result.append("Please re-read the failed regions with aeve_read and copy the lines exactly.")
    return "\\n".join(result)'''

# Replace old aeve_edit
content = re.sub(
    r'@register\("aeve_edit".*?(?=@register)',
    new_aeve_edit + '\n\n',
    content,
    flags=re.DOTALL
)

# Remove multi_edit entirely
content = re.sub(
    r'@register\("multi_edit".*?(?=@register)',
    '',
    content,
    flags=re.DOTALL
)

pathlib.Path(r'D:\Aeve\thinking\executor.py').write_text(content, encoding='utf-8')
print("Successfully replaced aeve_edit and removed multi_edit in executor.py")
