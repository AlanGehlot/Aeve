import pathlib
content = pathlib.Path('core.py').read_text(encoding='utf-8')
content = content.replace('recent_tags_str = "\n".join(recent_tags_list)', 'recent_tags_str = "\\n".join(recent_tags_list)')
content = content.replace('context = f"Recent Context Tags (Full search failed):\n{recent_tags_str}"', 'context = f"Recent Context Tags (Full search failed):\\n{recent_tags_str}"')
pathlib.Path('core.py').write_text(content, encoding='utf-8')
