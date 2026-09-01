import os
import tempfile
from aeve_anchor.markers import insert_markers, list_markers
from aeve_anchor.fingerprint import compute_fingerprint, apply_edit_with_lock

SAMPLE_CODE = """
def func_a():
    return "A"

def func_b():
    return "B"
"""

def test_compute_fingerprint():
    marked = insert_markers(SAMPLE_CODE, "python")
    markers = list_markers(marked, "python")
    
    info_a = next(i for i in markers.values() if i.qualified_name == "func_a")
    fp1 = compute_fingerprint(info_a)
    
    # Check stable
    assert compute_fingerprint(info_a) == fp1

def test_apply_edit_with_lock_success():
    with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix=".py") as tmp:
        marked = insert_markers(SAMPLE_CODE, "python")
        tmp.write(marked)
        tmp_path = tmp.name
        
    try:
        markers = list_markers(marked, "python")
        info_a = next(i for i in markers.values() if i.qualified_name == "func_a")
        
        expected_fp = compute_fingerprint(info_a)
        m_id = next(m_id for m_id, info in markers.items() if info.qualified_name == "func_a")
        
        new_code = "def func_a():\n    return 'AAAA'\n"
        res = apply_edit_with_lock(tmp_path, "python", m_id, new_code, expected_fp)
        assert res == "applied"
        
        with open(tmp_path, 'r', encoding='utf-8') as f:
            new_source = f.read()
        assert "AAAA" in new_source
        assert "func_b" in new_source
    finally:
        os.unlink(tmp_path)

def test_apply_edit_with_lock_conflict():
    with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix=".py") as tmp:
        marked = insert_markers(SAMPLE_CODE, "python")
        tmp.write(marked)
        tmp_path = tmp.name
        
    try:
        markers = list_markers(marked, "python")
        m_id = next(m_id for m_id, info in markers.items() if info.qualified_name == "func_a")
        
        res = apply_edit_with_lock(tmp_path, "python", m_id, "def func_a(): pass\n", "wrong_fingerprint")
        assert res == "conflict"
    finally:
        os.unlink(tmp_path)
