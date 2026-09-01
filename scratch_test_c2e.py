import code2english as c2e

src = """
def update_state(self, is_active):
    if not is_active:
        return False
    self.state = True
    return True
"""
sym = c2e.SymbolDict()
units = c2e.units_for_source(src, "dummy.py", sym)
for u in units:
    print(u.english)
