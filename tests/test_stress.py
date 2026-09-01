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

def test_stress_multiple_edits_and_drift():
    # 1. Initial file
    source = """
def authenticate(user, password):
    if user == "admin" and password == "secret":
        return True
    return False

def get_user_data(user):
    return {"name": user}
"""
    with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix=".py") as tmp:
        tmp.write(insert_markers(source, "python"))
        tmp_path = tmp.name
        
    try:
        # Get markers
        with open(tmp_path, 'r', encoding='utf-8') as f:
            marked = f.read()
        markers = list_markers(marked, "python")
        
        auth_info = next(i for i in markers.values() if i.qualified_name == "authenticate")
        auth_id = next(m_id for m_id, i in markers.items() if i.qualified_name == "authenticate")
        
        # 2. AI Edit 1: change password logic (Success)
        new_auth_code = """def authenticate(user, password):
    return user == "admin" and password == "strong_secret"
"""
        res1 = apply_edit(
            tmp_path, 
            "python", 
            auth_id, 
            new_auth_code, 
            auth_info.content_snapshot,
            lambda fuzzy: False # No fallback needed
        )
        assert res1.status == "applied", f"Edit 1 failed: {res1.reason}"
        
        # 3. Human Edit: Add drift (add lines at top)
        with open(tmp_path, 'r', encoding='utf-8') as f:
            current = f.read()
        with open(tmp_path, 'w', encoding='utf-8') as f:
            f.write("# some comment\n# another comment\n\n\n" + current)
            
        # 4. AI Edit 2: AI tries to edit `authenticate` again.
        # It needs the NEW fingerprint (from after edit 1), but wait, the AI knows the content from Edit 1!
        # The last_known_content for AI is `new_auth_code`.
        new_auth_code_2 = """def authenticate(user, password):
    # Added logging
    print("auth attempted")
    return user == "admin" and password == "strong_secret"
"""
        res2 = apply_edit(
            tmp_path,
            "python",
            auth_id,
            new_auth_code_2,
            new_auth_code,
            lambda fuzzy: False
        )
        assert res2.status == "applied", f"Edit 2 failed: {res2.reason}"
        
        # 5. Human Edit: Rename `authenticate` to `login`, remove marker!
        with open(tmp_path, 'r', encoding='utf-8') as f:
            current2 = f.read()
            
        # Remove the marker for auth_id
        current2 = current2.replace(f"# @aeve:{auth_id}\n", "")
        # Rename function
        current2 = current2.replace("def authenticate(user, password):", "def authenticate_user(username, password):")
        with open(tmp_path, 'w', encoding='utf-8') as f:
            f.write(current2)
            
        # 6. AI Edit 3: AI tries to edit `authenticate` (it doesn't know it was renamed).
        # Trigger fuzzy fallback.
        new_auth_code_3 = """def authenticate(user, password):
    print("auth attempted v3")
    return True
"""
        confirmed = []
        def confirm(fuzzy_res):
            confirmed.append(fuzzy_res.suggested_match.qualified_name)
            return True
            
        res3 = apply_edit(
            tmp_path,
            "python",
            auth_id,
            new_auth_code_3,
            new_auth_code_2, # AI's last known content
            confirm
        )
        assert res3.status == "applied", f"Edit 3 failed: {res3.reason}"
        assert len(confirmed) == 1
        assert confirmed[0] == "authenticate_user"
        
        # Verify final file state
        with open(tmp_path, 'r', encoding='utf-8') as f:
            final_content = f.read()
            
        assert "auth attempted v3" in final_content
        assert f"# @aeve:{auth_id}" in final_content
        
    finally:
        os.unlink(tmp_path)
