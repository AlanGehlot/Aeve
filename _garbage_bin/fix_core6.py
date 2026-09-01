import pathlib
content = pathlib.Path('core.py').read_text(encoding='utf-8')
if 'import asyncio' not in content[:500]:
    content = 'import asyncio\n' + content
    pathlib.Path('core.py').write_text(content, encoding='utf-8')
