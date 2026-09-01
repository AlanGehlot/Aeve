path = 'd:/Aeve/thinking/web_locator.py'
with open(path, 'r', encoding='utf-8') as f:
    content = f.read()

content = content.replace('byf: dict = {}', 'byf: Dict[str, List[str]] = {}')

with open(path, 'w', encoding='utf-8') as f:
    f.write(content)
