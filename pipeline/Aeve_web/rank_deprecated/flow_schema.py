"""flow_schema -- the model emits OPERATIONS, not pseudo-code, and it is checked.

WHY NOT PSEUDO-CODE

The old path was: ask for Python, substitute `%wild%` with a regex, guess at
the layout with a `'): '` reflow, `ast.parse` it, symbolically execute it, and
take whatever came out. Four transformations between the model's intent and the
operations the scorer compares, each able to change the answer, none able to
report that it had.

Here the model calls `submit_flow` and hands over the operation list directly.
There is no parse step, no reflow, no wildcard substitution -- and the `kind`
field is an ENUM, so the provider itself refuses an operation type that does not
exist. The failure mode where a flow silently becomes one `RETURN` cannot be
expressed.

WHAT THE EVIDENCE ACTUALLY SAYS, INCLUDING AGAINST THIS FILE

`subagent_20_intents_original.json`, a real batch in the pseudo-code format:
20/20 parse, 19/20 produce more than one path, median 2 paths, and a healthy
spread of operation kinds including TRY/EXCEPT and loops. The pseudo-code route
WORKS. An earlier note here claimed 19/20 failed to parse; that measurement was
taken from a copy that had been pasted through a chat window, which flattened
the indentation. It was wrong and it is withdrawn.

So this file is not justified by the pseudo-code format failing. It is justified
only by what validation buys: an enum the provider enforces, paths the model
must enumerate rather than have derived, slots that express "I do not know this
name" without a `%wild%` hack, and a validator that can reject a stub -- which
is what `dataset_all_intents.json` needed and did not have. Those are real, and
they are also available WITHOUT changing the format, by validating the derived
paths instead of the JSON. Both routes are supported; neither is forced.

The operand signatures are produced by `symbolic`'s own evaluator (see
`op_signature`), so whichever route is used there is one notion of what a
signature looks like.

PATHS ARE ENUMERATED, NOT DERIVED

The scorer consumes execution PATHS. Asking for one blob and deriving them adds
the step where 345 guesses collapsed to a single straight line. So the model
lists the paths itself: "if the guard fails" is one path, "if it succeeds" is
another. That is the CPG shape being overlaid, stated as such.

NAMES ARE OPTIONAL AND BOTH KINDS ARE USEFUL

An identifier may be a SLOT (`v0`, `f1`) when the model has no idea what things
are called, or a real guess (`connect`, `timeout`) when the report suggests
one. Both go through the same canonicaliser: a slot yields `iso` = `v0` and a
strict form nothing will match, a real guess additionally has a chance at
`MATCH_STRICT`. The six-outcome feature vector prices the difference, so the
model is never punished for admitting it does not know.

VALIDATION IS THE POINT

`validate_flow` raises `FlowError` with a hint written FOR THE MODEL, so the
regeneration loop can hand the complaint back instead of resending the same
prompt. `assert_corpus_sane` is the check that would have caught the stub: if
the flows are all the same, the structural layer is measuring nothing.
"""
from __future__ import annotations

import ast
import json
import re
from typing import Dict, List

from errors import FlowError, require
import symbolic as S
from symbolic import canonicalise

#: Statement kinds a guess may use. A subset of `symbolic.KINDS`: the ones a
#: person could reasonably infer from a bug report. `LOOP_EMPTY`, `NESTED_DEF`
#: and `IMPORT` are omitted deliberately -- nobody guesses those from a symptom,
#: and offering them invites noise.
OP_KINDS = (
    "ASSIGN", "CALL", "RETURN", "RAISE", "BRANCH_TRUE", "BRANCH_FALSE",
    "LOOP_BODY", "TRY", "EXCEPT", "FINALLY", "WITH", "ASSERT", "YIELD",
    "AUGASSIGN", "BREAK", "CONTINUE",
)

#: Comparison and arithmetic operators, named as Python's AST names them so the
#: guess and the real code produce identical signatures.
COMPARE_OPS = ("Eq", "NotEq", "Lt", "LtE", "Gt", "GtE", "In", "NotIn",
               "Is", "IsNot")
ARITH_OPS = ("Add", "Sub", "Mult", "Div", "FloorDiv", "Mod", "Pow",
             "BitAnd", "BitOr")
BOOL_OPS = ("And", "Or", "Not")
ALL_OPS = COMPARE_OPS + ARITH_OPS + BOOL_OPS

#: A slot (`v0`, `f2`) or a real guessed identifier, or one of the constants.
IDENT = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_]{0,39}|CONST|NONE|TRUE|FALSE)$")
MIN_OPS = 2          # one RETURN is not a flow; that is the stub we shipped
MAX_OPS = 32
MAX_PATHS = 8
MAX_NAMES = 12   # real batches come back with 9-10; trimming buys nothing


# --------------------------------------------------------------------------- #
def tool_spec() -> dict:
    """The function-calling schema. Enums here are enforced by the provider,
    which is the cheapest validation available -- it happens before a token of
    ours is spent."""
    op = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": list(OP_KINDS),
                     "description": "The statement type."},
            "target": {"type": "string",
                       "description": "Slot or name being written, for "
                                      "ASSIGN/AUGASSIGN. e.g. 'v0' or 'result'."},
            "callee": {"type": "string",
                       "description": "Function called, if any. A slot ('f0') "
                                      "when you cannot name it, a real guess "
                                      "('connect') when the report suggests one."},
            "args": {"type": "array", "items": {"type": "string"},
                     "maxItems": 6,
                     "description": "Slots ('v0'), guessed names, or the "
                                    "constants CONST / NONE / TRUE / FALSE."},
            "operator": {"type": "string", "enum": list(ALL_OPS),
                         "description": "For a comparison or arithmetic, the "
                                        "operator. Use with exactly 2 args."},
        },
        "required": ["kind"],
        "additionalProperties": False,
    }
    return {
        "type": "function",
        "function": {
            "name": "submit_flow",
            "description": (
                "Describe the SHAPE of the function that contains the bug. "
                "Do not describe the fix."),
            "parameters": {
                "type": "object",
                "properties": {
                    "possible_names": {
                        "type": "array", "items": {"type": "string"},
                        "minItems": 1, "maxItems": MAX_NAMES,
                        "description": "Identifiers the buggy function might "
                                       "plausibly be called. Ten is fine; "
                                       "there is no cost to extra guesses."},
                    "name_confidence": {
                        "type": "number", "minimum": 0.0, "maximum": 1.0,
                        "description": "0.0 if the report gives you no idea "
                                       "what anything is called; 1.0 if it "
                                       "names the function outright. Read "
                                       "literally: it decides how far the "
                                       "ranker trusts names over structure."},
                    "paths": {
                        "type": "array", "minItems": 1, "maxItems": MAX_PATHS,
                        "description": (
                            "One entry per EXECUTION PATH through the function "
                            "-- the guard failing is one path, the guard "
                            "passing is another. If you use BRANCH_TRUE you "
                            "must also give the BRANCH_FALSE path."),
                        "items": {
                            "type": "object",
                            "properties": {
                                "note": {"type": "string",
                                         "description": "What this path is, "
                                                        "in a few words."},
                                "ops": {"type": "array", "items": op,
                                        "minItems": MIN_OPS,
                                        "maxItems": MAX_OPS,
                                        "description": "The operations in "
                                                       "order along this path."},
                            },
                            "required": ["ops"],
                            "additionalProperties": False,
                        }},
                },
                "required": ["possible_names", "name_confidence", "paths"],
                "additionalProperties": False,
            },
        },
    }


SYSTEM = """\
A user filed the bug report below against a codebase you cannot see.

Describe the SHAPE of the function that contains the bug -- not the fix.

Call submit_flow. For each EXECUTION PATH through the function, list the \
operations in order. Two paths through an `if` means two entries: one \
containing BRANCH_TRUE, one containing BRANCH_FALSE. A function that can raise \
has a path that ends in RAISE.

Name things when the report gives you a reason to (`connect`, `timeout`, \
`retries`) and use slots when it does not (`v0`, `v1` for values, `f0`, `f1` \
for functions). Reuse the same slot for the same thing within a path -- that \
consistency is what gets matched. Admitting you do not know a name costs you \
nothing; inventing one costs accuracy.

Set name_confidence honestly. It is read literally: low confidence makes the \
ranker lean on the structure you just described instead of on the names.

A single RETURN is not a flow. If you cannot say anything about the shape \
beyond "it returns something", give the operations you DO expect -- a call, a \
comparison, a raise."""


# --------------------------------------------------------------------------- #
def _ident(x, where):
    require(isinstance(x, str) and IDENT.match(x),
            f"{where}: {x!r} is not a slot, an identifier or a constant "
            f"(expected e.g. 'v0', 'f1', 'connect', 'CONST', 'NONE')",
            FlowError)
    return x


#: A value the model could not name. `symbolic` tags constants by TYPE, so an
#: unknown literal gets its own tag: it iso-matches another unknown constant and
#: -- because `shape_of` reduces every bare value to `VAL` -- shape-matches a
#: real literal of any type. That is exactly the strength of evidence "there is
#: a constant here" deserves.
_UNKNOWN_CONST = ...

_CONST_NODE = {"CONST": _UNKNOWN_CONST, "NONE": None, "TRUE": True,
               "FALSE": False}


def _node(tok: str):
    """One identifier as a real AST node."""
    if tok in _CONST_NODE:
        return ast.Constant(value=_CONST_NODE[tok])
    return ast.Name(id=tok, ctx=ast.Load())


def op_signature(op: dict, i: int, p: int) -> str:
    """One operation -> the raw operand signature.

    THE SIGNATURE IS NOT BUILT HERE. The operation is turned into real `ast`
    nodes and handed to `symbolic`'s own evaluator, so the guess and the
    candidate function are formatted by ONE implementation.

    The first version of this file assembled the strings itself --
    `CALL(<f>name,args)`, `COMPARE(GtE,a,b)` -- mirroring `symbolic.ev` by
    hand. That is the same duplicate-format-knowledge bug this package exists
    to remove: if `ev` ever changed how it renders a call, `MATCH_ISO` and
    `MATCH_SHAPE` would stop firing and NOTHING would raise. The structural
    layer would simply go quiet, which is precisely how 345 guesses turned into
    a constant without anyone noticing.

    Building the AST instead keeps what the JSON schema is actually for -- an
    enum the provider enforces, paths the model must enumerate, slots for
    honest ignorance, a validator that can reject a stub -- while giving up
    nothing to the pseudo-code route, whose only real advantage was sharing
    the executor.
    """
    where = f"path {p}, op {i}"
    args = op.get("args") or []
    require(isinstance(args, list) and len(args) <= 6,
            f"{where}: args must be a list of at most 6 entries", FlowError)
    args = [_ident(a, where) for a in args]
    operator = op.get("operator")
    callee = op.get("callee")

    if callee is not None:
        _ident(callee, where)
        node = ast.Call(func=ast.Name(id=callee, ctx=ast.Load()),
                        args=[_node(a) for a in args], keywords=[])
    elif operator is not None:
        require(operator in ALL_OPS,
                f"{where}: unknown operator {operator!r}", FlowError)
        require(len(args) == 2,
                f"{where}: operator {operator!r} needs exactly 2 args, got "
                f"{len(args)}", FlowError)
        left, right = _node(args[0]), _node(args[1])
        if operator in COMPARE_OPS:
            node = ast.Compare(left=left, ops=[getattr(ast, operator)()],
                               comparators=[right])
        elif operator in BOOL_OPS:
            node = ast.BoolOp(op=getattr(ast, operator)(), values=[left, right])
        else:
            node = ast.BinOp(left=left, op=getattr(ast, operator)(), right=right)
    elif len(args) == 1:
        node = _node(args[0])
    elif args:
        node = ast.Tuple(elts=[_node(a) for a in args], ctx=ast.Load())
    else:
        return ""
    return S._Executor().ev(node, S.State())


def validate_flow(obj, case=None) -> dict:
    """Raise FlowError unless `obj` is a well-formed, non-degenerate flow."""
    require(isinstance(obj, dict), "the reply is not a JSON object", FlowError)
    for k in ("possible_names", "name_confidence", "paths"):
        require(k in obj, f"missing required field {k!r}", FlowError)

    names = obj["possible_names"]
    require(isinstance(names, list) and 1 <= len(names) <= MAX_NAMES,
            f"possible_names must be 1..{MAX_NAMES} entries", FlowError)
    for n in names:
        require(isinstance(n, str) and n.strip(),
                "possible_names contains an empty entry", FlowError)

    conf = obj["name_confidence"]
    require(isinstance(conf, (int, float)) and not isinstance(conf, bool)
            and 0.0 <= float(conf) <= 1.0,
            f"name_confidence must be a number in [0, 1], got {conf!r}",
            FlowError)

    paths = obj["paths"]
    require(isinstance(paths, list) and 1 <= len(paths) <= MAX_PATHS,
            f"paths must be 1..{MAX_PATHS} entries", FlowError)

    kinds_seen = set()
    meaningful = 0
    for p, path in enumerate(paths):
        require(isinstance(path, dict) and isinstance(path.get("ops"), list),
                f"path {p}: must be an object with an 'ops' list", FlowError)
        ops = path["ops"]
        require(MIN_OPS <= len(ops) <= MAX_OPS,
                f"path {p}: {len(ops)} operations, expected "
                f"{MIN_OPS}..{MAX_OPS}. A single RETURN is not a flow -- give "
                f"the call, comparison or raise you expect before it.",
                FlowError)
        for i, op in enumerate(ops):
            require(isinstance(op, dict), f"path {p}, op {i}: not an object",
                    FlowError)
            kind = op.get("kind")
            require(kind in OP_KINDS,
                    f"path {p}, op {i}: kind {kind!r} is not one of "
                    f"{', '.join(OP_KINDS)}", FlowError)
            kinds_seen.add(kind)
            if kind not in ("RETURN", "BREAK", "CONTINUE"):
                meaningful += 1
            if op.get("target") is not None:
                _ident(op["target"], f"path {p}, op {i}")
            op_signature(op, i, p)          # validates args/operator/callee

    require(meaningful >= 1,
            "every operation is a RETURN. That is the stub that made 345 "
            "guesses identical -- describe what the function DOES before it "
            "returns.", FlowError)

    # A branch you do not enumerate is not a branch. The scorer matches whole
    # paths, so an unlisted alternative is a path it can never align against.
    if "BRANCH_TRUE" in kinds_seen or "BRANCH_FALSE" in kinds_seen:
        require(len(paths) >= 2,
                "you used a BRANCH but gave only one path. List the other "
                "side too -- the one where the condition goes the other way.",
                FlowError)
    return obj


def flow_to_paths(flow: dict):
    """A validated flow -> [[(kind, strict, iso)]], canonicalised like code."""
    out = []
    for p, path in enumerate(flow["paths"]):
        ops = [(op["kind"], op_signature(op, i, p))
               for i, op in enumerate(path["ops"])]
        if ops:
            out.append(canonicalise(ops))
    return out


def fingerprint(flow: dict) -> str:
    """A flow's structure, ignoring names -- for the degeneracy check."""
    return json.dumps([[o[2] for o in p] for p in flow_to_paths(flow)],
                      sort_keys=True)


def assert_corpus_sane(flows: Dict[int, dict], min_distinct=0.5):
    """THE CHECK THAT WAS MISSING.

    345 intents shared one `flow_pseudo_code`, so the structural layer scored
    every case against the same single operation and nothing said so. A set of
    guesses that are all the same shape is not data; it is a stuck generator.
    """
    n = len(flows)
    require(n > 0, "no flows at all", FlowError)
    prints = {fingerprint(f) for f in flows.values()}
    require(len(prints) >= max(2, int(min_distinct * n)) or n < 4,
            f"DEGENERATE FLOWS: {n} guesses share only {len(prints)} distinct "
            f"structure(s) (expected at least "
            f"{max(2, int(min_distinct * n))}).\n"
            f"  This is what happened to dataset_all_intents.json: every entry "
            f"was 'def process(x): return x',\n"
            f"  so the structural layer scored a constant and the reported "
            f"Hit@k measured lexical matching only.\n"
            f"  Regenerate the intents before building features.", FlowError)
    lens = sorted(len(f["paths"]) for f in flows.values())
    return {"n": n, "distinct": len(prints),
            "median_paths": lens[len(lens) // 2],
            "single_path": sum(1 for x in lens if x == 1)}
