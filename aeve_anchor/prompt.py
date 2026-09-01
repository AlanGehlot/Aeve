def format_file_for_llm(source: str, language: str) -> str:
    """
    Given raw source code, insert markers if they don't exist, 
    and wrap the result in XML-like <file> tags for LLM context.
    """
    from aeve_anchor.markers import insert_markers
    marked_source = insert_markers(source, language)
    return f"<file>\n{marked_source}\n</file>"

def get_edit_schema() -> dict:
    """
    Returns the JSON Schema definition for the edit_symbol tool.
    """
    return {
        "name": "edit_symbol",
        "description": "Edit a specific code unit (function/class) using its 6-character marker ID.",
        "parameters": {
            "type": "object",
            "properties": {
                "marker_id": {
                    "type": "string",
                    "description": "The 6-character ID found in the comment above the target unit."
                },
                "new_code": {
                    "type": "string",
                    "description": "The complete, rewritten code for the unit. Must be fully valid."
                },
                "last_known_content": {
                    "type": "string",
                    "description": "What the AI last saw as the content of this unit (for safety verification)."
                }
            },
            "required": ["marker_id", "new_code", "last_known_content"]
        }
    }
