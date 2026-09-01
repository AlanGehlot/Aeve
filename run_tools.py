import subprocess, sys, json

# Run find_symbol
result1 = subprocess.run(
    [sys.executable, "tool_cli.py", json.dumps({"name": "find_symbol", "args": {"queries": ["login", "maintenance", "session"], "limit": 10}})],
    capture_output=True, text=True
)
print("=== find_symbol ===")
print(result1.stdout)
print(result1.stderr)

# Run aeve_prune
result2 = subprocess.run(
    [sys.executable, "tool_cli.py", json.dumps({"name": "aeve_prune", "args": {"file": "crossfile_test/auth.py", "query": "login button broken"}})],
    capture_output=True, text=True
)
print("=== aeve_prune ===")
print(result2.stdout)
print(result2.stderr)
