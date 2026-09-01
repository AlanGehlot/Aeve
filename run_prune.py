import subprocess, sys, json

# Prune auth.py
result = subprocess.run(
    [sys.executable, "tool_cli.py", json.dumps({"name": "aeve_prune", "args": {"file": "crossfile_test/auth.py", "query": "login button state broken after maintenance"}})],
    capture_output=True, text=True
)
print("=== aeve_prune auth.py ===")
print(result.stdout)
print(result.stderr)

# Prune cache_manager.py
result2 = subprocess.run(
    [sys.executable, "tool_cli.py", json.dumps({"name": "aeve_prune", "args": {"file": "crossfile_test/cache_manager.py", "query": "evict stale sessions login"}})],
    capture_output=True, text=True
)
print("=== aeve_prune cache_manager.py ===")
print(result2.stdout)
print(result2.stderr)
