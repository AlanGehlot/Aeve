import sys
sys.path.insert(0, 'd:/Aeve')
import code2english as c2e

path = "d:/ha_core/homeassistant/components/enigma2/__init__.py"
with open(path, 'r', encoding='utf-8') as f:
    src = f.read()

sym = c2e.SymbolDict()
units = c2e.units_for_source(src, path, sym)
for u in units:
    if u.qname == "async_setup_entry":
        print("ENG:")
        print(u.english)
        print("---")
