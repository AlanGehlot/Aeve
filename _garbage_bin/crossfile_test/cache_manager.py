# cache_manager.py — the ACTUAL bug is here
# This file silently mutates a global dict that auth.py depends on.
# Nothing in this file mentions "auth", "login", or "button".

_registry = {}

def warm_cache(keys):
    """Pre-populate the registry with default values."""
    for k in keys:
        _registry[k] = {"ttl": 300, "active": True}

def evict_stale(max_age=600):
    """Remove entries older than max_age. BUG: accidentally clears ALL entries."""
    # BUG: should be selective eviction, but someone wrote .clear()
    _registry.clear()

def get_entry(key):
    return _registry.get(key)

def set_entry(key, value):
    _registry[key] = value
