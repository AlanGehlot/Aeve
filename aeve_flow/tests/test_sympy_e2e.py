import json
import sys

sys.path.append(r"D:\Aeve")
from aeve_flow.adapter import try_localize_and_fix
from aeve_flow.overlap import overlap

print("Loading test_intent_sympy.json...")
intent = json.load(open("test_intent_sympy.json"))

with open("sympy_buggy.py", "r", encoding="utf-8") as f:
    source = f.read()

print("\n[Orchestrator] Running aeve_flow on 'sympy_buggy.py'...")



res = try_localize_and_fix({"sympy_buggy.py": source}, intent)

print("\n--- RESULTS FROM SAFETY GRAPH ---")
for ap in res.applied:
    print(f"SUCCESS: {ap['id']}: fixed {ap['before']} -> {ap['after']}")

for miss in res.missing:
    print(f"MISSING: {miss['id']}: {miss['note']}")

for nr in res.needs_runtime:
    print(f"NEEDS RUNTIME: {nr['id']}: {nr['note']}")
