import pathlib

content = pathlib.Path(r'D:\Aeve\thinking\executor.py').read_text(encoding='utf-8')

new_tool = '''@register("write_file", mutating=True)
async def _execute_write_file(args: Dict[str, Any]) -> str:
    """Create or overwrite a file entirely."""
    file_path = args.get("file")
    content = args.get("content")
    if not file_path or content is None:
        return "Error: write_file requires 'file' and 'content' arguments."
    try:
        path = resolve_path(file_path)
    except PathNotAllowed as e:
        return f"Error: {e}"
    checkpoint_id = _checkpoint_paths("write_file", [path])
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(content)
    except Exception as e:
        return f"Error writing file: {e}"
    note_file_written(path)
    _forget_symbol_cache()
    checkpoint_note = f" Checkpoint: {checkpoint_id}." if checkpoint_id else ""
    return f"Successfully wrote {len(content)} bytes to {file_path}.{checkpoint_note}"


@register("aeve_edit", mutating=True)'''

if '@register("aeve_edit", mutating=True)' in content:
    content = content.replace('@register("aeve_edit", mutating=True)', new_tool)
    pathlib.Path(r'D:\Aeve\thinking\executor.py').write_text(content, encoding='utf-8')
    print("Added write_file tool to executor.py")
else:
    print("Failed to find injection point.")
