"""Constructed fixture for the MISSING-code case.

(The value-fix experiment runs on real git code — binary_search.py. A missing
side-effect *call* is rare in an algorithms repo, so this is a small, clearly
labelled fixture.)

`register` creates an account and logs it, but the requirement says it must ALSO
notify the new user by email — and that call is absent. There is nothing here to
"fix": a whole call must be GENERATED and inserted. That is the one job that
genuinely needs the small model, and the one we haven't tested until now.
"""

#: test seam — the spy oracle inspects this to see whether (and how) send_email
#: was actually called.
_EMAILS = []


def send_email(to, subject, body):
    _EMAILS.append({"to": to, "subject": subject, "body": body})
    return True


def register(user, store):
    account = store.create(user)
    log_event("registered", account.id)
    # MISSING: notify the newly registered user by email.
    return account


def log_event(kind, ref):
    return None
