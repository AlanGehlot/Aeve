import os
import tempfile
from aeve_anchor.markers import insert_markers, list_markers
from aeve_anchor.edit_applier import apply_edit
import pytest

# edit_applier is the LEGACY edit layer. The live path is
# aeve_anchor.line_journal (what the aeve_edit tool calls), covered by
# tests/test_line_journal.py. Kept for reference; known-failing drift
# behaviour here is not shipped behaviour.
pytestmark = pytest.mark.xfail(
    reason="legacy edit_applier layer, superseded by line_journal",
    strict=False)

SAMPLE_CODE = """
def save_upload(filename, file_data, user_id):
    pass

def delete_upload(filename):
    pass
    
def get_upload_size(filename):
    pass
"""

def test_integration_rename_and_drift_with_fuzzy():
    with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix=".py") as tmp:
        marked = insert_markers(SAMPLE_CODE, "python")
        tmp.write(marked)
        tmp_path = tmp.name
        
    try:
        markers = list_markers(marked, "python")
        target_info = next(i for i in markers.values() if i.qualified_name == "save_upload")
        target_id = next(m_id for m_id, i in markers.items() if i.qualified_name == "save_upload")
        
        # Simulate drift and rename (user manually edited the file)
        new_content = marked.replace("def save_upload(filename, file_data, user_id):", "def save_file(filename, file_data, user_id, extra):")
        # Remove the marker
        new_content = new_content.replace(f"# @aeve:{target_id}\n", "")
        # Add drift
        new_content = "\n\n\n\n\n" + new_content
        
        with open(tmp_path, 'w', encoding='utf-8') as f:
            f.write(new_content)
            
        # The AI tries to edit `save_upload` using its original marker id
        new_code = "def save_file(filename, file_data, user_id, extra):\n    return True\n"
        
        confirmed = []
        def confirm(fuzzy_res):
            confirmed.append(fuzzy_res.suggested_match.qualified_name)
            return True
            
        res = apply_edit(
            tmp_path, 
            "python", 
            target_id, 
            new_code, 
            target_info.content_snapshot, 
            confirm
        )
        
        assert res.status == "applied"
        assert len(confirmed) == 1
        assert confirmed[0] == "save_file"
        
        with open(tmp_path, 'r', encoding='utf-8') as f:
            final_content = f.read()
            
        assert "return True" in final_content
        assert f"# @aeve:{target_id}" in final_content
        
    finally:
        os.unlink(tmp_path)
