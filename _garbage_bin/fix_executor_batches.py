import pathlib
content = pathlib.Path('thinking/executor.py').read_text(encoding='utf-8')
old_logic = '''    if not isinstance(raw_batches, list) or not raw_batches:
        return None, "Error: batches must be a non-empty list of positive batch numbers."
    try:
        batches = sorted({int(batch) for batch in raw_batches})
    except (TypeError, ValueError):
        return None, "Error: batches must contain integers."'''
new_logic = '''    import re
    parsed_batches = set()
    if not isinstance(raw_batches, list):
        raw_batches = [raw_batches] if raw_batches else []
    for item in raw_batches:
        item_str = str(item)
        def repl_range(m):
            s, e = int(m.group(1)), int(m.group(2))
            if s <= e and e - s < 100:
                return ' '.join(str(x) for x in range(s, e+1))
            return m.group(0)
        item_str = re.sub(r'(\d+)\s*-\s*(\d+)', repl_range, item_str)
        for n in re.findall(r'\d+', item_str):
            parsed_batches.add(int(n))
    if not parsed_batches:
        return None, "Error: Could not extract any positive batch numbers from batches."
    batches = sorted(parsed_batches)'''
content = content.replace(old_logic, new_logic)
pathlib.Path('thinking/executor.py').write_text(content, encoding='utf-8')
