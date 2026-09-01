path = 'd:/Aeve/thinking/web_locator.py'
with open(path, 'r', encoding='utf-8') as f:
    lines = f.read().splitlines()

start = -1
end = -1
for i, l in enumerate(lines):
    if l.startswith('def render_shortlist'):
        start = i
    if start != -1 and l.startswith('def render_source'):
        end = i - 2
        break

old_func = '''def render_shortlist(funcs) -> str:
    """One line per file. No JSON -- measured at 23-29% of the payload for
    nothing -- and no name deduplication, which was tried and made it WORSE:
    a path is written once per file here, so inverting to name->files pays a
    ~40 char path per occurrence to save a ~29 char name."""
    byf: dict = {}
    for e in funcs.values():
        byf.setdefault(e["rel"], []).append(e["name"])
    return "\\n".join(f"{p}: {', '.join(sorted(set(v)))}"
                     for p, v in sorted(byf.items()))'''

out = lines[:start] + old_func.splitlines() + lines[end+1:]
content = '\n'.join(out) + '\n'

# Fix the prompt
content = content.replace(
    'You will be provided with snippets of code for each candidate function (including the signature and the specific lines that triggered the search hit). Use these snippets to identify the function most likely to contain the bug.',
    'A line "dir/file.py: a, b, c" means those functions are in that file. The same \\\nfunction name can appear in several files; they are different functions.'
)

with open(path, 'w', encoding='utf-8') as f:
    f.write(content)
print("Reverted")
