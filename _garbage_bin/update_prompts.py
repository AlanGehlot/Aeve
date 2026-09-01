import pathlib
import re

content = pathlib.Path(r'D:\Aeve\thinking\prompts.py').read_text(encoding='utf-8')

new_prompt = '''9. eve_edit
   - Usage: For code changes using batch coordinates from eve_read. You can pass a single edit, or a list of multiple coordinated edits using the "edits" array. If some edits fail, valid ones will still be applied.
   - Example 1 (Single): {"file": "auth.py", "batches": ["batch1"], "search_block": "old_code()", "replace_block": "new_code()"}
   - Example 2 (Multiple): {"edits": [{"file": "x.py", "batches": ["batch1"], "search_block": "old", "replace_block": "new"}, {"file": "y.py", "batches": ["batch2"], "search_block": "old", "replace_block": "new"}]}'''

# Replace aeve_edit and multi_edit blocks
content = re.sub(
    r'9\. eve_edit.*?10\. eve_flow',
    new_prompt + '\n\n10. eve_flow',
    content,
    flags=re.DOTALL
)

pathlib.Path(r'D:\Aeve\thinking\prompts.py').write_text(content, encoding='utf-8')
print("Successfully updated prompts.py")
