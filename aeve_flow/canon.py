"""
Canonical, language-neutral representation that BOTH sides normalize into.

The whole point of Aeve_Flow is to compare two things in ONE shared vocabulary:

    code (any language)  --parse-->  [Construct, Construct, ...]   (CodeGraph)
    intent (big LLM)     --fill----> [Expectation, Expectation, ...] (Intent)

and then overlap them.

The single most important design rule here is FAITHFUL, VALUE-PRESERVING
normalization: when we canonicalize `row == 7` we keep the `7` verbatim. A
model-style "translation" that paraphrases `row == 7` into "checks the last
rank" would erase the exact difference the overlap is hunting for. So the
frontends canonicalize *structure* (the node TYPE: an `if_statement` in one
language and a `function_item` in another both map to the same canonical kind)
while copying every LEAF value (literals, identifiers, callee names) straight
from the source text. Uniform shape, exact values. That is what lets a diff
localize a bug instead of smoothing it away.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional


# ---- canonical construct kinds ------------------------------------------
# Every language frontend maps its own node types onto these names.
BRANCH = "branch"    # if / when / match-guard whose test is a comparison
COMPARE = "compare"  # a == b, a < b, ...  (standalone, e.g. inside a return)
CALL = "call"        # f(x, y)
ASSIGN = "assign"    # x = expr
RETURN = "return"    # return expr

ALL_KINDS = (BRANCH, COMPARE, CALL, ASSIGN, RETURN)


# ---- data-flow snapshot map ---------------------------------------------
_MISSING = object()


class FlowMap:
    """Immutable persistent map used for a construct's `flows_from` snapshot
    (the local var -> value bindings visible AT that construct).

    Tagging every node with the running snapshot used to cost a full ``dict``
    ``.copy()`` per node -> O(nodes * vars), i.e. quadratic in a big scope
    (a 120 KB module took ~22 s just here). Extending a FlowMap instead shares
    structure with its parent and is O(1), so the whole pass is O(n) in time and
    memory. Reads are dict-like and lazy: nothing pays to materialise a snapshot
    unless it is actually inspected."""
    __slots__ = ("_k", "_v", "_parent")

    def __init__(self, k=None, v=None, parent=None):
        self._k = k
        self._v = v
        self._parent = parent

    def set(self, key, value) -> "FlowMap":
        """Return a NEW map = self + {key: value}. O(1), shares self."""
        return FlowMap(key, value, self)

    def get(self, key, default=None):
        node = self
        while node is not None and node._k is not None:
            if node._k == key:
                return node._v          # nearest binding wins (shadowing)
            node = node._parent
        return default

    def __getitem__(self, key):
        r = self.get(key, _MISSING)
        if r is _MISSING:
            raise KeyError(key)
        return r

    def __contains__(self, key) -> bool:
        node = self
        while node is not None and node._k is not None:
            if node._k == key:
                return True
            node = node._parent
        return False

    def _materialize(self) -> dict:
        out: dict = {}
        node = self
        while node is not None and node._k is not None:
            if node._k not in out:      # walk newest->oldest, keep newest
                out[node._k] = node._v
            node = node._parent
        return out

    def keys(self):
        return self._materialize().keys()

    def values(self):
        return self._materialize().values()

    def items(self):
        return self._materialize().items()

    def __iter__(self):
        return iter(self._materialize())

    def __len__(self) -> int:
        return len(self._materialize())

    def __bool__(self) -> bool:
        return self._k is not None

    def copy(self) -> dict:
        return self._materialize()

    def __repr__(self) -> str:
        return f"FlowMap({self._materialize()!r})"


#: shared empty snapshot -- immutable, so one instance is safe to reuse.
EMPTY_FLOW = FlowMap()


@dataclass
class Construct:
    """One normalized piece of code. Fields not relevant to a kind stay None.

    All string fields hold VERBATIM source text (via the language's own
    unparser / node text), never a paraphrase.
    """
    kind: str
    op: Optional[str] = None          # comparison operator for BRANCH / COMPARE
    left: Optional[str] = None        # left operand text
    right: Optional[str] = None       # right operand text  <- the `7` lives here
    callee: Optional[str] = None      # called name for CALL
    args: List[str] = field(default_factory=list)  # arg texts for CALL
    target: Optional[str] = None      # assignment target
    value: Optional[str] = None       # assign / return value text
    flows_from: dict = field(default_factory=dict) # simple local data flow
    line: int = 0
    col: int = 0                      # start column (for span-precise editing)
    end_line: int = 0
    end_col: int = 0
    byte_start: int = 0               # tree-sitter byte offsets (unicode-correct edits)
    byte_end: int = 0
    lang: str = ""
    raw: str = ""                     # original source slice, for reporting
    path: str = ""                    # hierarchical address, e.g. module/binary_search/while@34/cond
    scope: str = ""                   # owning scope path, e.g. module/binary_search

    def short(self) -> str:
        if self.kind == BRANCH:
            return f"branch[{self.left} {self.op} {self.right}]  (line {self.line})"
        if self.kind == COMPARE:
            return f"compare[{self.left} {self.op} {self.right}]  (line {self.line})"
        if self.kind == CALL:
            return f"call[{self.callee}({', '.join(self.args)})]  (line {self.line})"
        if self.kind == ASSIGN:
            return f"assign[{self.target} = {self.value}]  (line {self.line})"
        if self.kind == RETURN:
            return f"return[{self.value}]  (line {self.line})"
        return f"{self.kind}  (line {self.line})"


@dataclass
class CodeGraph:
    """The whole file, normalized. A flat construct list is enough for the
    branch/call overlap; edges/data-flow are a v2 concern (see README)."""
    lang: str
    constructs: List[Construct] = field(default_factory=list)

    def by_kind(self, kind: str) -> List[Construct]:
        return [c for c in self.constructs if c.kind == kind]

    def __len__(self) -> int:
        return len(self.constructs)
