"""
THE CORE: overlap the intent Expectations onto the CodeGraph.

This is the "check if the logic is different from the user graph" step. For each
expectation we (1) LOCATE the matching construct in the code, then (2) check its
VALUE against what the intent requires. The verdict names exactly what happened:

    OK                located, value matches
    MISSING           nothing matched `match`            -> structural bug
    VALUE_DIVERGENCE  located, but value != expected     -> logic/value bug  ← row==7
    UNCHECKABLE       `expect` needs a fact the graph
                      does not carry                     -> run the test

The engine is deliberately honest about its own blind spot: it never guesses. If
an expectation asks about something the flat graph cannot resolve (e.g. a
data-flow binding like "arg0 must be the signup user"), it returns UNCHECKABLE
rather than a false OK or a false alarm. UNCHECKABLE is the signal to fall
through to the runtime test — the only oracle for value facts the intent did not
pin.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

from .canon import CodeGraph, Construct, BRANCH, COMPARE, CALL, ASSIGN, RETURN
from .intent import Intent, Expectation

OK = "OK"
MISSING = "MISSING"
VALUE_DIVERGENCE = "VALUE_DIVERGENCE"
UNCHECKABLE = "UNCHECKABLE"

_DIVERGENT = (MISSING, VALUE_DIVERGENCE)


@dataclass
class Finding:
    expectation_id: str
    verdict: str
    severity: str
    note: str = ""
    expected: str = ""
    actual: str = ""
    diverged_field: str = ""
    line: int = 0
    path: str = ""

    def __str__(self) -> str:
        loc = f" (line {self.line})" if self.line else ""
        core = f"[{self.verdict}] {self.expectation_id}{loc}"
        if self.verdict == VALUE_DIVERGENCE:
            return f"{core}: expected {self.expected!r}, code has {self.actual!r}"
        if self.verdict == MISSING:
            return f"{core}: nothing in the code matched {self.note or 'the locator'}"
        if self.verdict == UNCHECKABLE:
            return f"{core}: {self.note}"
        return core


@dataclass
class Report:
    findings: List[Finding] = field(default_factory=list)

    @property
    def divergences(self) -> List[Finding]:
        return [f for f in self.findings if f.verdict in _DIVERGENT]

    @property
    def clean(self) -> bool:
        return not self.divergences

    def summary(self) -> str:
        from collections import Counter
        c = Counter(f.verdict for f in self.findings)
        return "  ".join(f"{k}={c[k]}" for k in (OK, VALUE_DIVERGENCE, MISSING, UNCHECKABLE) if c[k])


# ---- locating ------------------------------------------------------------
def _locate(constructs, exp: Expectation) -> Optional[Construct]:
    """Find the construct an expectation is about, using its `match` keys. Beyond
    left/op/callee, `match` may carry `scope` and/or `path` to disambiguate the
    same operand across functions (e.g. `low` in two different defs)."""
    if exp.kind in (BRANCH, COMPARE):
        kinds = (BRANCH, COMPARE)
    else:
        kinds = (exp.kind,)
        
    want_left = exp.match.get("left")
    want_op = exp.match.get("op")
    want_callee = exp.match.get("callee")
    want_target = exp.match.get("target")
    for c in constructs:
        if c.kind not in kinds:
            continue
        if not _scope_ok(c, exp) or not _path_ok(c, exp):
            continue
        if want_left is not None and _norm(c.left) != _norm(want_left):
            continue
        if want_op is not None and c.op != want_op:
            continue
        if want_callee is not None and _norm(c.callee) != _norm(want_callee):
            continue
        if want_target is not None and _norm(c.target) != _norm(want_target):
            continue
        return c
    return None


def _scope_ok(c: Construct, exp: Expectation) -> bool:
    want = exp.match.get("scope")
    if not want:
        return True
    s = c.scope or ""
    return s == want or s.endswith("/" + want) or s.split("/")[-1] == want


def _path_ok(c: Construct, exp: Expectation) -> bool:
    want = exp.match.get("path")
    if not want:
        return True
    p = c.path or ""
    return p == want or p.endswith(want)


def _norm(s: Optional[str]) -> str:
    """Compare operand/callee texts robustly: trim and collapse inner spaces so
    `user.email` == `user . email`, but NEVER alter the token itself (7 stays 7)."""
    if s is None:
        return ""
    return " ".join(s.split())


# ---- checking one expectation -------------------------------------------
def _check(construct: Construct, exp: Expectation) -> Finding:
    if exp.kind in (BRANCH, COMPARE):
        return _check_compare(construct, exp)
    if exp.kind == CALL:
        return _check_call(construct, exp)
    if exp.kind == ASSIGN:
        return _check_assign(construct, exp)
    if exp.kind == RETURN:
        return _check_return(construct, exp)
    return Finding(exp.id, UNCHECKABLE, exp.severity,
                   note=f"kind {exp.kind!r} not supported by this engine")


def _check_compare(c: Construct, exp: Expectation) -> Finding:
    exp_right = exp.expect.get("right")
    exp_op = exp.expect.get("op")
    if exp_right is None and exp_op is None:
        return Finding(exp.id, UNCHECKABLE, exp.severity, line=c.line,
                       note="expectation set no `right`/`op` to check")
    if exp_op is not None and c.op != exp_op:
        return Finding(exp.id, VALUE_DIVERGENCE, exp.severity, line=c.line,
                       expected=exp_op, actual=c.op, diverged_field="op",
                       note=f"{c.left} {c.op} {c.right} should use operator {exp_op!r}")
    if exp_right is not None and _norm(c.right) != _norm(exp_right):
        return Finding(exp.id, VALUE_DIVERGENCE, exp.severity, line=c.line,
                       expected=str(exp_right), actual=str(c.right), diverged_field="right")
    return Finding(exp.id, OK, exp.severity, line=c.line)


def _check_call(c: Construct, exp: Expectation) -> Finding:
    exp_callee = exp.expect.get("callee")
    if exp_callee is not None and _norm(c.callee) != _norm(exp_callee):
        return Finding(exp.id, VALUE_DIVERGENCE, exp.severity, line=c.line,
                       expected=exp_callee, actual=c.callee, diverged_field="callee",
                       note=f"callee diverged: expected {exp_callee!r}, found {c.callee!r}")
                       
    idx = exp.expect.get("arg_index")
    want = exp.expect.get("arg")
    if idx is None or want is None:
        return Finding(exp.id, OK if exp.severity == "structure" else UNCHECKABLE,
                       exp.severity, line=c.line,
                       note="" if exp.severity == "structure"
                       else "no arg_index/arg to check; presence confirmed, value not")
    if idx >= len(c.args):
        return Finding(exp.id, VALUE_DIVERGENCE, exp.severity, line=c.line,
                       expected=f"arg[{idx}]={want}", actual=f"only {len(c.args)} arg(s)", diverged_field=f"arg_{idx}")
    
    actual_arg = c.args[idx]
    if _norm(actual_arg) != _norm(want):
        # Check simple local data flow
        resolved_val = c.flows_from.get(actual_arg)
        if resolved_val is None or _norm(resolved_val) != _norm(want):
            return Finding(exp.id, VALUE_DIVERGENCE, exp.severity, line=c.line,
                           expected=str(want), actual=str(actual_arg), diverged_field=f"arg_{idx}")
                           
    return Finding(exp.id, OK, exp.severity, line=c.line)

def _check_assign(c: Construct, exp: Expectation) -> Finding:
    want_val = exp.expect.get("value")
    if want_val is None:
        return Finding(exp.id, OK if exp.severity == "structure" else UNCHECKABLE,
                       exp.severity, line=c.line,
                       note="" if exp.severity == "structure" else "no value to check; presence confirmed, value not")
    if _norm(c.value) != _norm(want_val):
        return Finding(exp.id, VALUE_DIVERGENCE, exp.severity, line=c.line,
                       expected=str(want_val), actual=str(c.value), diverged_field="value")
    return Finding(exp.id, OK, exp.severity, line=c.line)

def _check_return(c: Construct, exp: Expectation) -> Finding:
    want_val = exp.expect.get("value")
    if want_val is None:
        return Finding(exp.id, OK if exp.severity == "structure" else UNCHECKABLE,
                       exp.severity, line=c.line,
                       note="" if exp.severity == "structure" else "no value to check; presence confirmed, value not")
                       
    actual_val = c.value
    if _norm(actual_val) != _norm(want_val):
        resolved_val = c.flows_from.get(actual_val)
        if resolved_val is None or _norm(resolved_val) != _norm(want_val):
            return Finding(exp.id, VALUE_DIVERGENCE, exp.severity, line=c.line,
                           expected=str(want_val), actual=str(actual_val), diverged_field="value")
    return Finding(exp.id, OK, exp.severity, line=c.line)


# ---- the overlap --------------------------------------------------------
def overlap(intent: Intent, graph) -> Report:
    """Overlay every expectation onto the code and collect findings. `graph` may
    be a flat CodeGraph (has `.constructs`) or a list of Constructs — e.g. the
    flattened CPG (cpg.Block.flatten()), which additionally carries scope/path."""
    constructs = graph.constructs if hasattr(graph, "constructs") else list(graph)
    report = Report()
    for exp in intent.expectations:
        located = _locate(constructs, exp)
        if located is None:
            report.findings.append(Finding(
                exp.id, MISSING, exp.severity,
                note=_locator_desc(exp)))
            continue
        finding = _check(located, exp)
        finding.path = located.path        # so a fix can re-find the exact node
        report.findings.append(finding)
    return report


def _locator_desc(exp: Expectation) -> str:
    bits = []
    for k in ("callee", "left", "op"):
        if exp.match.get(k) is not None:
            bits.append(f"{k}={exp.match[k]!r}")
    return f"{exp.kind}[{', '.join(bits)}]" if bits else exp.kind
