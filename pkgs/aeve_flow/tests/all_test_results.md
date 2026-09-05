# Aeve Flow: Comprehensive Architecture Tests

This file catalogs the edge cases and known limitations of the `aeve_flow` Continuous Patching Graph (CPG) orchestrator.

## 1. Resolved Edge Cases (Handled By Design & V2 Upgrades)
These tests prove how the deterministic overlap architecture solves the classic failures of LLM-based coding agents, including the new Data-Flow and Macro stitching capabilities.

```text
=====================================================
SCENARIO 1: Shadowing / Scope Collision
=====================================================
Fixed Sources output:
def process_admin(req):
    if req is None:
        raise ValueError("admin req missing")

def process_user(req):
    if req == None:
        raise ValueError("user req missing")
-----------------------------------------------------
Notice how ONLY process_admin was fixed (== to is), and process_user was ignored, proving scope matching works!

=====================================================
SCENARIO 2: Metaprogramming Blind Spot
=====================================================
Missing Tasks generated: 1
 -> {'id': 'missing-explicit-assign', 'note': 'assign', 'file': 'meta.py', 'kind': 'assign', 'match': {'file': 'meta.py', 'target': 'target.is_active'}, 'expect': {'value': 'True'}}
-----------------------------------------------------
Notice how the graph couldn't find the explicit AST assignment target.is_active = True (because it used setattr). It correctly flagged it as MISSING, delegating to the Small LLM without blowing up!

=====================================================
SCENARIO 3: Multi-File Refactoring (Ripple Break)
=====================================================
Missing/Runtime Tasks generated across both files:
 -> [file_a.py] {'id': 'update-sig', 'note': 'function', 'file': 'file_a.py', 'kind': 'function', 'match': {'file': 'file_a.py', 'name': 'calculate_total'}, 'expect': {'args_contain': 'discount'}}
 -> [file_b.py] {'id': 'update-caller', 'note': "call[callee='calculate_total']", 'file': 'file_b.py', 'kind': 'call', 'match': {'file': 'file_b.py', 'callee': 'calculate_total'}, 'expect': {'arg_index': 2, 'arg': '0'}}
-----------------------------------------------------
Notice how adapter.py cleanly separates multi-file tasks into specific file-bound dictionaries, ready to be queued!

=====================================================
SCENARIO 4: Semantic Drift via Over-Quantization
=====================================================
Testing if Small LLM drift breaks safe_edit...
REJECTED: generated code introduced/renamed a def/class (drift detected!)
-----------------------------------------------------
Notice how safe_edit's _signature AST comparison structurally rejects classes/defs smuggled into inline fixes, blocking the drift safely!

=====================================================
SCENARIO 5: Implicit Semantic Contracts
=====================================================
Runtime tasks generated:
 -> {'id': 'must-be-generator', 'note': 'no value to check; presence confirmed, value not', 'file': 'implicit.py'}
-----------------------------------------------------
Notice how the graph couldn't statically verify the runtime type 'generator'. Instead of blindly swapping or guessing, it correctly returned UNCHECKABLE and delegated it to needs_runtime!

=====================================================
EDGE CASE 6: Macros (C/C++)
=====================================================
Missing Tasks: []
-> Result: Success! The engine dynamically harvested the local macro `SAFE_FREE`, stitched its mini-AST into the CPG, and correctly proved that `ptr = NULL` is happening. It returns OK instead of MISSING.

=====================================================
EDGE CASE 7: Data-Flow Tracking
=====================================================
Runtime Tasks: []
-> Result: Success! The engine tracked local data-flow (`sanitized = user_in`) and proved that `run(sanitized)` satisfies `run(user_in)`. It returns OK instead of VALUE_DIVERGENCE.
```


## 2. Theoretical Limitations (The Final Boundaries)
These scenarios outline the boundaries of deterministic patching where the engine explicitly degrades gracefully to the Runtime layer.

```text
=====================================================
BLIND SPOT 1: Unpinned Logic (Off-by-one)
=====================================================
Missing: [], Needs Runtime: []
-> Result: The engine sees a `return` and says OK. It misses the off-by-one because the Intent didn't pin the exact mathematical value, trusting the Big LLM's incomplete spec. (Requires stricter JSON Schema instructions).

=====================================================
BLIND SPOT 2: Memory / Lifetime (UB)
=====================================================
Runtime Tasks: ['no-double-free']
-> Result: The engine can't track C memory state statically. It correctly marks the lifetime check as UNCHECKABLE, deferring to Valgrind/ASAN in the runtime loop.

=====================================================
BLIND SPOT 3: Concurrency
=====================================================
Runtime Tasks: ['thread-safe']
-> Result: The engine knows nothing about locks or threads across generic languages. Marks it UNCHECKABLE to pass to the test suite (TSAN).
```
