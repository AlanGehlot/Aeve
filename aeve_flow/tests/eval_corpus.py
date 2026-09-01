import json

# Format: (name, category, buggy_src, ground_truth, intent_dict)

CORPUS = [
    # ---------------------------------------------------------
    # CATEGORY: Wrong Operator
    # ---------------------------------------------------------
    (
        "operator_1_requests_status", 
        "in_coverage",
        "def raise_for_status(self):\n    if self.status_code > 400:\n        raise HTTPError('Client Error')\n",
        "def raise_for_status(self):\n    if self.status_code >= 400:\n        raise HTTPError('Client Error')\n",
        {
            "requirement": "Must raise HTTP error if status code is greater than or equal to 400",
            "language": "python",
            "expectations": [{"id": "check-status", "kind": "compare", "match": {"file": "req.py", "scope": "raise_for_status", "left": "self.status_code"}, "expect": {"op": ">=", "right": "400"}, "severity": "logic"}]
        }
    ),
    (
        "operator_2_flask_auth",
        "in_coverage",
        "def check_auth(user):\n    if user.role != 'admin':\n        return False\n    return True\n",
        "def check_auth(user):\n    if user.role == 'admin':\n        return False\n    return True\n",
        {
            "requirement": "Must return False if user role is not admin",
            "language": "python",
            "expectations": [{"id": "check-role", "kind": "compare", "match": {"file": "auth.py", "scope": "check_auth", "left": "user.role"}, "expect": {"op": "!=", "right": "'admin'"}, "severity": "logic"}]
        }
    ),
    (
        "operator_3_c_bounds",
        "in_coverage",
        "int read_buf(int idx) {\n    if (idx <= MAX_LEN) return buf[idx];\n    return -1;\n}",
        "int read_buf(int idx) {\n    if (idx < MAX_LEN) return buf[idx];\n    return -1;\n}",
        {
            "requirement": "Must check if idx is strictly less than MAX_LEN",
            "language": "c",
            "expectations": [{"id": "bounds", "kind": "compare", "match": {"file": "buf.c", "scope": "read_buf", "left": "idx"}, "expect": {"op": "<", "right": "MAX_LEN"}, "severity": "logic"}]
        }
    ),
    # ---------------------------------------------------------
    # CATEGORY: Wrong Constant / Value
    # ---------------------------------------------------------
    (
        "value_1_retry_count",
        "in_coverage",
        "def attempt_conn():\n    retries = 5\n    while retries > 0:\n        connect()\n",
        "def attempt_conn():\n    retries = 3\n    while retries > 0:\n        connect()\n",
        {
            "requirement": "Retries must be initialized to 3",
            "language": "python",
            "expectations": [{"id": "retry-init", "kind": "assign", "match": {"file": "conn.py", "scope": "attempt_conn", "target": "retries"}, "expect": {"value": "3"}, "severity": "logic"}]
        }
    ),
    (
        "value_2_return_bool",
        "in_coverage",
        "def is_valid(data):\n    if not data:\n        return True\n",
        "def is_valid(data):\n    if not data:\n        return False\n",
        {
            "requirement": "Must return False if data is empty",
            "language": "python",
            "expectations": [{"id": "ret-false", "kind": "return", "match": {"file": "val.py", "scope": "is_valid"}, "expect": {"value": "False"}, "severity": "logic"}]
        }
    ),
    (
        "value_3_c_pointer",
        "in_coverage",
        "void reset(char* p) {\n    p = 1;\n}",
        "void reset(char* p) {\n    p = NULL;\n}",
        {
            "requirement": "Pointer p must be reset to NULL",
            "language": "c",
            "expectations": [{"id": "reset-ptr", "kind": "assign", "match": {"file": "ptr.c", "scope": "reset", "target": "p"}, "expect": {"value": "NULL"}, "severity": "logic"}]
        }
    ),
    # ---------------------------------------------------------
    # CATEGORY: Wrong Call Arg
    # ---------------------------------------------------------
    (
        "arg_1_send_email",
        "in_coverage",
        "def notify(user, admin):\n    send_email(user.email, 'Alert')\n",
        "def notify(user, admin):\n    send_email(admin.email, 'Alert')\n",
        {
            "requirement": "Must send alert email to the admin's email address",
            "language": "python",
            "expectations": [{"id": "email-target", "kind": "call", "match": {"file": "notif.py", "scope": "notify", "callee": "send_email"}, "expect": {"arg_index": 0, "arg": "admin.email"}, "severity": "logic"}]
        }
    ),
    # ---------------------------------------------------------
    # CATEGORY: Missing Call
    # ---------------------------------------------------------
    (
        "missing_1_close_file",
        "in_coverage",
        "def process():\n    f = open('data.txt')\n    read(f)\n",
        "def process():\n    f = open('data.txt')\n    read(f)\n    f.close()\n",
        {
            "requirement": "Must close the file after reading",
            "language": "python",
            "expectations": [{"id": "close-file", "kind": "call", "match": {"file": "proc.py", "scope": "process", "callee": "f.close"}, "expect": {}, "severity": "structure"}]
        }
    ),
    # ---------------------------------------------------------
    # CATEGORY: Control Group (Out of Coverage)
    # ---------------------------------------------------------
    (
        "control_1_unpinned_logic",
        "out_of_coverage",
        "def calc(x):\n    return x + 1\n", # Bug: should be x + 2
        "def calc(x):\n    return x + 2\n",
        {
            "requirement": "Must return the incremented value",
            "language": "python",
            "expectations": [{"id": "ret", "kind": "return", "match": {"file": "calc.py", "scope": "calc"}, "expect": {}, "severity": "logic"}] # BIG LLM FAILURE: didn't pin value
        }
    ),
    (
        "control_2_memory_leak",
        "out_of_coverage",
        "void do_work() {\n    char* data = malloc(10);\n    // missing free\n}",
        "void do_work() {\n    char* data = malloc(10);\n    free(data);\n}",
        {
            "requirement": "Must free data before returning to prevent memory leak",
            "language": "c",
            "expectations": [{"id": "free-mem", "kind": "call", "match": {"file": "mem.c", "scope": "do_work", "callee": "free"}, "expect": {"memory_lifetime": "safe"}, "severity": "logic"}]
        }
    ),
    (
        "control_3_concurrency",
        "out_of_coverage",
        "def update_cache(k, v):\n    cache[k] = v\n",
        "def update_cache(k, v):\n    with lock:\n        cache[k] = v\n",
        {
            "requirement": "Cache update must be thread-safe",
            "language": "python",
            "expectations": [{"id": "safe-cache", "kind": "assign", "match": {"file": "cache.py", "scope": "update_cache", "target": "cache[k]"}, "expect": {"thread_safe": "true"}, "severity": "logic"}]
        }
    )
]
