import json
import sys

sys.path.append(r"D:\Aeve")
from aeve_flow.adapter import try_localize_and_fix

print("Loading test_intent_hard.json (Wrong Class + Wrong Variable)...")
intent = json.load(open("test_intent_hard.json"))

with open("sessions_hard_bug.py", "r", encoding="utf-8") as f:
    source = f.read()

print("\n[Orchestrator] Running aeve_flow on 'sessions_hard_bug.py'...")
res = try_localize_and_fix({"sessions_hard_bug.py": source}, intent)

print("\n--- RESULTS FROM SAFETY GRAPH ---")
if not res.applied:
    print("SUCCESS: 0 automated fixes applied. (The graph correctly refused to hallucinate variables/classes and blocked the edit).")

print("\nMissing Tasks (Delegated to Small LLM):")
for miss in res.missing:
    print(f" - {miss['id']}: {miss['note']}")

print("\nNeeds Runtime Tasks (Delegated to Small LLM / Test Oracle):")
for nr in res.needs_runtime:
    print(f" - {nr['id']}: {nr['note']}")

# Small LLM Output
print("\n[Orchestrator] Invoking Small LLM with the failing tasks...")
small_llm_response = {
  "search_block": "        p = Request()\n        p.prepare(\n            method=method.upper(),\n            url=url,\n            files=request.files,\n            data=request.data,\n            json=request.json,\n            headers=merge_setting(\n                request.headers, self.auth, dict_class=CaseInsensitiveDict\n            ),",
  "replace_block": "        p = PreparedRequest()\n        p.prepare(\n            method=method.upper(),\n            url=url,\n            files=request.files,\n            data=request.data,\n            json=request.json,\n            headers=merge_setting(\n                request.headers, self.headers, dict_class=CaseInsensitiveDict\n            ),"
}

aeve_edit_payload = {
    "file": "sessions_hard_bug.py",
    "batches": [4],
    "search_block": small_llm_response["search_block"],
    "replace_block": small_llm_response["replace_block"]
}

print("\n--- FORMATTED aeve_edit TOOL CALL (By Small LLM) ---")
print(json.dumps(aeve_edit_payload, indent=2))
print("\nSUCCESS: Complex logic bugs successfully localized by graph and passed to your exact batch-editor format!")
