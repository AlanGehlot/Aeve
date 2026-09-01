"""Runtime oracle for the missing-call case: a spy on send_email. It loads a
FRESH copy of the module from a given source string, drives register(), and
checks the user was actually emailed. Buggy (missing call) -> FAIL; after the
generated call is inserted -> PASS."""
from __future__ import annotations

import importlib.util
import os
import tempfile
import types
from typing import Tuple


def _load_module(source: str):
    p = os.path.join(tempfile.mkdtemp(), "notify_under_test.py")
    open(p, "w").write(source)
    spec = importlib.util.spec_from_file_location("notify_under_test", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def check_notifies(source: str) -> Tuple[bool, str]:
    mod = _load_module(source)
    mod._EMAILS.clear()
    user = types.SimpleNamespace(email="alice@example.com", name="Alice")
    store = types.SimpleNamespace(create=lambda u: types.SimpleNamespace(id=1, user=u))
    try:
        mod.register(user, store)
    except Exception as e:
        return False, f"register raised {type(e).__name__}: {e}"
    sent = mod._EMAILS
    if not sent:
        return False, "register sent no email (the notification call is missing)"
    if sent[0]["to"] != "alice@example.com":
        return False, f"email went to {sent[0]['to']!r}, not the user's address"
    return True, f"user notified at {sent[0]['to']!r}"


if __name__ == "__main__":
    import sys
    here = os.path.dirname(os.path.abspath(__file__))
    src = open(os.path.join(here, "notify_missing.py")).read()
    ok, detail = check_notifies(src)
    print(("PASS" if ok else "FAIL"), "-", detail)
    sys.exit(0 if ok else 1)
