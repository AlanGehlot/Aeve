import sys
sys.path.insert(0, 'd:\\Aeve')
import c2e_web

with open('dummy.asm', 'r') as f:
    src = f.read().splitlines()

m = c2e_web.polyglot_func_map(src, 'dummy.asm')
print(m)
