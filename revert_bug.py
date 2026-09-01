import os
path = 'd:/Aeve/thinking/executor.py'
with open(path, 'r', encoding='utf-8') as f:
    lines = f.read().splitlines()

out = []
skip = False
for line in lines:
    if 'if do_fix and len(wr["shortlist"]) >= 1:' in line:
        skip = True
    if 'return _render_web(wr, do_fix)' in line and skip:
        skip = False
        out.append(line)
        continue
    if not skip:
        out.append(line)

with open(path, 'w', encoding='utf-8') as f:
    f.write('\n'.join(out) + '\n')
print("Done")
