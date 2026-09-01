import pytest
from aeve_anchor.markers import insert_markers, strip_markers, list_markers, DuplicateMarkerError

SAMPLE_CODE = """
class MyClass:
    def method_one(self):
        pass
        
    def method_two(self):
        pass

def standalone_func():
    pass
"""

def test_insert_markers():
    marked = insert_markers(SAMPLE_CODE, "python")
    assert marked.count("@aeve:") == 4

def test_strip_markers():
    marked = insert_markers(SAMPLE_CODE, "python")
    stripped = strip_markers(marked, "python")
    assert "@aeve:" not in stripped
    # Check that code runs and looks similar
    assert "def method_one" in stripped

def test_list_markers():
    marked = insert_markers(SAMPLE_CODE, "python")
    markers = list_markers(marked, "python")
    assert len(markers) == 4
    
    types = [m.unit_type for m in markers.values()]
    assert "class" in types
    assert types.count("method") == 2
    assert "function" in types

def test_idempotent_insert():
    marked = insert_markers(SAMPLE_CODE, "python")
    marked_again = insert_markers(marked, "python")
    assert marked == marked_again
    assert marked.count("@aeve:") == 4


