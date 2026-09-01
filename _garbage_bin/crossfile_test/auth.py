# auth.py — the user THINKS the bug is here
# This file is perfectly correct. The login button works fine.
# The real problem is that cache_manager.evict_stale() nukes the session.

from cache_manager import get_entry, set_entry, warm_cache, evict_stale

_sessions = {}

def create_session(user_id, token):
    """Create a new login session and cache the token."""
    _sessions[user_id] = token
    set_entry(f"session:{user_id}", {"token": token, "role": "user"})
    return True

def validate_session(user_id):
    """Check if the user's session is still valid."""
    entry = get_entry(f"session:{user_id}")
    if entry is None:
        return False  # Session expired or was evicted
    return entry.get("token") is not None

def login(username, password):
    """Authenticate user and create session."""
    # Dummy auth logic
    if len(username) > 0 and len(password) > 3:
        token = f"tok_{username}_{hash(password)}"
        create_session(username, token)
        return {"success": True, "token": token}
    return {"success": False, "error": "Invalid credentials"}

def logout(user_id):
    """Destroy user session."""
    _sessions.pop(user_id, None)
    set_entry(f"session:{user_id}", None)

def get_login_button_state(user_id):
    """Returns whether the login button should show 'Login' or 'Logout'."""
    if validate_session(user_id):
        return "Logout"
    return "Login"

def run_maintenance():
    """Periodic cleanup — THIS CALL triggers the bug in cache_manager."""
    evict_stale(max_age=600)
