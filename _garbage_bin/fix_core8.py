import pathlib, re
content = pathlib.Path('core.py').read_text(encoding='utf-8')

# Fix the unterminated string literal for recent_tags_str
content = re.sub(r'recent_tags_str = \"\n\"\.\join\(recent_tags_list\)', 'recent_tags_str = \"\\\\n\".join(recent_tags_list)', content)
content = re.sub(r'context = f\"Recent Context Tags \(Full search failed\):\n\{recent_tags_str\}\"', 'context = f\"Recent Context Tags (Full search failed):\\\\n{recent_tags_str}\"', content)

pathlib.Path('core.py').write_text(content, encoding='utf-8')
