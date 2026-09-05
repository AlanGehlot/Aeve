"""
The intent side.

The BIG model fills a JSON document (schema: intent_tool.schema.json) that
describes what the code should do, in the SAME canonical vocabulary the code is
normalized into. This module loads that JSON into `Expectation`s the overlap
engine checks against the CodeGraph.

Each Expectation is a (match, expect) pair:

    match  = how to LOCATE the construct        (find the branch on `row`)
    expect = what its value/binding MUST be      (right operand == 0)

That split is the whole trick, and it makes the honest boundary explicit:

    match found + expect satisfied  -> OK
    match found + expect violated   -> VALUE_DIVERGENCE   (the row==7 bug)
    match not found                 -> MISSING            (a structural bug)
    expect needs a fact the graph
    does not carry                  -> UNCHECKABLE         (-> runtime test)

The big model supplies concrete values (write 0, not "the last rank"). A vague
expectation cannot be checked and will come back UNCHECKABLE by construction —
which is the truthful answer, not a failure.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class Expectation:
    id: str
    kind: str                       # branch | compare | call
    match: Dict[str, Any] = field(default_factory=dict)
    expect: Dict[str, Any] = field(default_factory=dict)
    severity: str = "logic"         # structure | logic
    note: str = ""


@dataclass
class Intent:
    requirement: str
    language: str
    expectations: List[Expectation] = field(default_factory=list)


def load_intent(data: "dict | str") -> Intent:
    """Accept a dict, a JSON string, or a path to a .json file."""
    if isinstance(data, Intent):
        return data
    if isinstance(data, str):
        if os.path.exists(data):
            with open(data, encoding="utf-8") as f:
                obj = json.load(f)
        else:
            obj = json.loads(data)
    elif isinstance(data, dict):
        obj = data
    else:
        raise TypeError(f"load_intent expects dict|str|path, got {type(data)}")

    exps = [
        Expectation(
            id=e["id"], kind=e["kind"],
            match=e.get("match", {}) or {},
            expect=e.get("expect", {}) or {},
            severity=e.get("severity", "logic"),
            note=e.get("note", ""),
        )
        for e in obj.get("expectations", [])
    ]
    return Intent(
        requirement=obj.get("requirement", ""),
        language=obj.get("language", ""),
        expectations=exps,
    )
