import sys
sys.path.insert(0, 'd:\\Aeve')
import c2e_web

with open('dummy.c', 'r') as f:
    src = f.read().splitlines()

m = c2e_web.polyglot_func_map(src, 'dummy.c')
print(m)
