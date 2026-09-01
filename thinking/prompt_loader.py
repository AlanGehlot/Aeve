"""
Prompts as data.

Every block lives in prompts_json/<id>.json with the metadata that decides
whether it is included:

    {"id": "asking", "phases": ["research","execution"], "order": 30,
     "requires": "allow_sub_agents", "text": "..."}

So a prompt can be edited, translated, A/B tested or replaced wholesale for a
customer without touching Python - and the same files can be diffed to see
exactly what changed between two runs, which is the thing you want when a
prompt edit changes behaviour and you need to know why.

`requires` names a flag that must be true for the block to be included; that is
how <subagents> stays out when sub-agents are off, and <architectural> out of
ordinary tasks.
"""
from __future__ import annotations

import glob as _glob
import json
import os
from typing import Any, Dict, List, Optional

PROMPTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prompts_json")

_CACHE: Optional[List[Dict[str, Any]]] = None


def load_blocks(directory: str = PROMPTS_DIR, refresh: bool = False) -> List[Dict[str, Any]]:
    global _CACHE
    if _CACHE is not None and not refresh:
        return _CACHE
    blocks = []
    for path in sorted(_glob.glob(os.path.join(directory, "*.json"))):
        try:
            with open(path, encoding="utf-8") as f:
                doc = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        if doc.get("text"):
            blocks.append(doc)
    blocks.sort(key=lambda b: (b.get("order", 100), b.get("id", "")))
    _CACHE = blocks
    return blocks


def build(phase: str, flags: Optional[Dict[str, bool]] = None,
          directory: str = PROMPTS_DIR) -> str:
    """Assemble the system prompt for a phase, honouring each block's `requires`."""
    flags = flags or {}
    parts = []
    for b in load_blocks(directory):
        if phase not in b.get("phases", []):
            continue
        need = b.get("requires")
        if need and not flags.get(need):
            continue
        parts.append(b["text"])
    return "\n\n".join(parts)


def block(block_id: str, directory: str = PROMPTS_DIR) -> str:
    for b in load_blocks(directory):
        if b.get("id") == block_id:
            return b["text"]
    return ""
