from aeve_flow.adapter import try_localize_and_fix
from aeve_flow.intent import load_intent
from pprint import pprint

# 1. Load the buggy source
with open("sessions_buggy.py", "r", encoding="utf-8") as f:
    buggy_source = f.read()

# 2. As the Big LLM, we analyze the requirement: 
# "When following redirects, authentication should be stripped if the hostname changes."
# We generate an intent that states the code MUST compare if the hostnames are DIFFERENT.
intent = {
    "requirement": "When following redirects, authentication should be stripped if the hostname changes.",
    "language": "python",
    "expectations": [
        {
            "id": "check-host-change",
            "kind": "branch",
            "match": {
                "file": "sessions_buggy.py",
                "left": "old_parsed.hostname"
            },
            "expect": {
                "op": "!=",
                "right": "new_parsed.hostname"
            },
            "severity": "logic",
            "note": "We must verify the hostname actually changed before stripping auth."
        }
    ]
}

print("Running aeve_flow adapter on very complex file (~800 lines of requests/sessions.py)...")
# 3. Call the refactored adapter
result = try_localize_and_fix({"sessions_buggy.py": buggy_source}, intent=intent)

print("\n--- RESULTS ---")
print(f"Fell back: {result.fell_back}")
if result.fell_back:
    print(f"Reason: {result.reason}")

print("\nApplied Fixes (VALUE_DIVERGENCE handled):")
for ap in result.applied:
    print(f"  - {ap['id']} in {ap['file']}: {ap['before']} -> {ap['after']}")

print("\nNeeds Runtime / Big LLM (UNCHECKABLE / unfixable):")
for nr in result.needs_runtime:
    print(f"  - {nr['id']} in {nr['file']}: {nr['note']}")

print("\nMissing (MISSING logic -> small LLM generation):")
for miss in result.missing:
    print(f"  - {miss['id']} in {miss['file']}")

if result.applied:
    fixed_src = result.fixed_sources["sessions_buggy.py"]
    if "if old_parsed.hostname != new_parsed.hostname:" in fixed_src:
        print("\nSUCCESS: The bug was deterministically found and fixed by the safety graph!")
    else:
        print("\nFAIL: The fix was not applied correctly in the source text.")
