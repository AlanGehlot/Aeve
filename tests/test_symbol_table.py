from aeve_anchor.symbol_table import SymbolTable
from aeve_anchor.markers import insert_markers

SAMPLE_CODE = """
class MyClass:
    def method_one(self):
        pass

def standalone_func():
    pass
"""

def test_symbol_table_lookup():
    marked = insert_markers(SAMPLE_CODE, "python")
    table = SymbolTable(marked, "python")
    
    m_ids = table.find_by_name("MyClass.method_one")
    assert len(m_ids) == 1
    
    info = table.get(m_ids[0])
    assert info.qualified_name == "MyClass.method_one"
    assert info.unit_type == "method"
    
    func_ids = table.find_by_name("standalone_func")
    assert len(func_ids) == 1
    info = table.get(func_ids[0])
    assert info.qualified_name == "standalone_func"

def test_empty_file():
    table = SymbolTable("", "python")
    assert len(table.all_markers()) == 0
    assert table.find_by_name("anything") == []
    assert table.get("123456") is None
