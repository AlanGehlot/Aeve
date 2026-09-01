import os
import tempfile
import pytest
from aeve_anchor.markers import insert_markers, list_markers
from aeve_anchor.resolver import resolve
from aeve_anchor.symbol_table import SymbolTable

SAMPLE_CODE = """
class MyClass:
    def method_one(self):
        pass

def target_func():
    return 42
"""

def test_resolve_exact_match():
    with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix=".py") as tmp:
        marked = insert_markers(SAMPLE_CODE, "python")
        tmp.write(marked)
        tmp_path = tmp.name
        
    try:
        markers = list_markers(marked, "python")
        target_id = next(m_id for m_id, info in markers.items() if info.qualified_name == "target_func")
        
        result = resolve(tmp_path, target_id, "python")
        assert result.status == "found"
        assert result.marker_info is not None
        assert result.marker_info.qualified_name == "target_func"
    finally:
        os.unlink(tmp_path)

def test_resolve_not_found():
    with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix=".py") as tmp:
        marked = insert_markers(SAMPLE_CODE, "python")
        tmp.write(marked)
        tmp_path = tmp.name
        
    try:
        result = resolve(tmp_path, "nonexistent", "python")
        assert result.status == "not_found"
    finally:
        os.unlink(tmp_path)

