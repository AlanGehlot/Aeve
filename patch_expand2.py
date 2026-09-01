import re
path = 'd:/Aeve/thinking/web_locator.py'
with open(path, 'r', encoding='utf-8') as f:
    content = f.read()

new_expand = '''def _expand_terms(words, web, extra=None, cap: int = 32):
    """Filter LLM-generated search terms against the project's own vocabulary."""
    seed = list(dict.fromkeys(list(words) + [str(x).lower() for x in (extra or []) if x]))
    try:
        vocab = set(web.vocab)
        more = set()
        for x in seed:
            if x in vocab and len(x) >= 3:
                more.add(x)
        return words, list(more)[:cap]
    except Exception as ex:
        logger.warning("web_locator: vocabulary filtering UNAVAILABLE (%s)", ex)
        return words, None'''

content = re.sub(r'def _expand_terms\(words, web, extra=None, cap: int = 32\):.*?return words, more', new_expand, content, flags=re.DOTALL)

with open(path, 'w', encoding='utf-8') as f:
    f.write(content)
print("Regex replaced _expand_terms")
