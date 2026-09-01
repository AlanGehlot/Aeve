import json
path = r'd:\Aeve\thinking\tools_json\aeve_flow.json'
with open(path, 'r', encoding='utf-8') as f:
    schema = json.load(f)

example = """An intelligent graph-based auto-fixer and code generator. Use this when you have a complex logic requirement. You fill out a JSON intent (describing structural and logic expectations), and aeve_flow will build a Semantic Code Property Graph (CPG) to localize the required changes and apply them safely.

CRITICAL USAGE EXAMPLE:
If a file has a bug where it checks `if (seen == NULL)` inside `PyEval_EvalFrameDefault`, but it SHOULD check `seen != NULL`, you first use `aeve_read` to read the code, then call `aeve_flow` with:
{
  "file": "ceval.c",
  "intent": {
    "requirement": "the PySet_New result is an allocation error check: seen != NULL",
    "language": "c",
    "expectations": [
      {
        "id": "null-check",
        "kind": "branch",
        "match": {"file": "ceval.c", "scope": "PyEval_EvalFrameDefault", "left": "seen", "op": "=="},
        "expect": {"op": "!="},
        "severity": "logic",
        "note": "Invert the allocation check so it correctly handles failure."
      }
    ]
  }
}
"""
schema['description'] = example

with open(path, 'w', encoding='utf-8') as f:
    json.dump(schema, f, indent=2)

print('Done updating schema description!')
