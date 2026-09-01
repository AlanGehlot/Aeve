from aeve_anchor.prompt import format_file_for_llm, get_edit_schema

def test_format_file_for_llm():
    source = "def test(): pass"
    formatted = format_file_for_llm(source, "python")
    assert formatted.startswith("<file>\n")
    assert formatted.endswith("\n</file>")
    assert "@aeve:" in formatted

def test_get_edit_schema():
    schema = get_edit_schema()
    assert schema["name"] == "edit_symbol"
    assert "marker_id" in schema["parameters"]["properties"]
    assert "new_code" in schema["parameters"]["properties"]
    assert "last_known_content" in schema["parameters"]["properties"]
