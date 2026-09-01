path = 'd:/Aeve/thinking/web_locator.py'
with open(path, 'r', encoding='utf-8') as f:
    lines = f.read().splitlines()

for i, l in enumerate(lines):
    if 'sig_str = "' in l and '".join' in l:
        lines[i] = l.replace('sig_str = ""', 'sig_str = "\\n"')
    if 'lines_str = "' in l and '".join' in l:
        lines[i] = l.replace('lines_str = ""', 'lines_str = "\\n"')
    if 'snippets.append("..."' in l:
        lines[i] = l.replace('snippets.append("..."', 'snippets.append("...\\n"')

out = []
for l in lines:
    if l == '":':
        continue
    if l == '".join(f"  {lo+1+i} | {l}" for i, l in enumerate(sig))':
        out[-1] = '        sig_str = "\\n".join(f"  {lo+1+i} | {l}" for i, l in enumerate(sig))'
    elif l == '".join(f"  {i+1} | {l}" for i, l in zip(range(max(0, fl-1), min(len(src), fl+2)), snip))':
        out[-1] = '            lines_str = "\\n".join(f"  {i+1} | {l}" for i, l in zip(range(max(0, fl-1), min(len(src), fl+2)), snip))'
    elif l == '            out.append(f"{header}':
        out.append(l)
    elif l == '{sig_str}':
        if out[-1] == '            out.append(f"{header}':
            pass
    elif l == '" + "':
        pass
    else:
        out.append(l)
