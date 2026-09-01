"""Deprecated compatibility import for the old split-route module.

The application has one authoritative route table in :mod:`aeve_server`.
Keeping this tiny re-export preserves imports without maintaining a divergent
second copy of every route.
"""
from aeve_server import app

__all__ = ["app"]
