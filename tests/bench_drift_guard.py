"""
100-case benchmark for drift_guard.assess.

Each case is a (BASE, OURS, THEIRS) triple whose label is known BY CONSTRUCTION,
not by running the classifier — so this is an independent test, not a tautology:

  SAFE  (50)
    - 25 disjoint-edit : OURS edits island A, THEIRS edits a separate island B
    - 25 pure-addition : THEIRS only ADDS a new, unlinked function
                         (the "a new function is not a conflict" case)
  INTERFERES (50)
    - 10 callee signature changed under us
    - 10 callee body changed (inside our neighbourhood)
    - 10 shared module global (they write what we read)
    - 10 a caller of ours changed
    - 10 a callee of ours was deleted

We care most about FALSE NEGATIVES (a real conflict called safe) — those are the
silent bugs. False positives only cost a needless LLM merge.
"""
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from drift_guard import assess       # noqa: E402


def fn(name, args=("x",), calls=(), reads=None, writes=None, tag=0):
    a = ", ".join(args)
    L = [f"def {name}({a}):"]
    if writes:
        L.append(f"    global {writes}")
        L.append(f"    {writes} = {writes} + 1")
    L.append(f"    acc = {reads if reads else tag}")
    for c in calls:
        L.append(f"    acc = acc + {c}({args[0]})")
    L.append(f"    return acc + {tag}")
    return "\n".join(L)


def render(funcs, glob=False):
    parts = (["STATE = 0"] if glob else []) + list(funcs)
    return "\n\n".join(parts) + "\n"


# --------------------------------------------------------------------------- #
# case generators — each returns (base, ours, theirs, label)
# --------------------------------------------------------------------------- #

def safe_edit(i):
    r = random.Random(1000 + i)
    A = [fn("a1", calls=["a2"], tag=1), fn("a2", calls=["a3"], tag=2), fn("a3", tag=3)]
    B = [fn("b1", calls=["b2"], tag=4), fn("b2", tag=5)]
    base = render(A + B)
    a_i = r.randrange(3)
    A2 = list(A); A2[a_i] = fn(["a1", "a2", "a3"][a_i],
                              calls=[["a2"], ["a3"], []][a_i], tag=90 + i)
    ours = render(A2 + B)
    b_i = r.randrange(2)
    B2 = list(B); B2[b_i] = fn(["b1", "b2"][b_i],
                              calls=[["b2"], []][b_i], tag=70 + i)
    theirs = render(A + B2)
    return base, ours, theirs, "SAFE"


def safe_add(i):
    A = [fn("a1", calls=["a2"], tag=1), fn("a2", tag=2)]
    base = render(A)
    ours = render([fn("a1", calls=["a2"], tag=90 + i), fn("a2", tag=2)])
    # THEIRS adds a brand-new function that links to nothing we touch
    theirs = render(A + [fn(f"z{i}", tag=200 + i)])
    return base, ours, theirs, "SAFE"


def i1_callee_sig(i):
    base = render([fn("a1", calls=["a2"], tag=1), fn("a2", tag=2), fn("a3", tag=3)])
    ours = render([fn("a1", calls=["a2"], tag=90 + i), fn("a2", tag=2), fn("a3", tag=3)])
    # a2 (our callee) gains a parameter under us
    theirs = render([fn("a1", calls=["a2"], tag=1),
                     fn("a2", args=("x", "y"), tag=50 + i), fn("a3", tag=3)])
    return base, ours, theirs, "INTERFERE"


def i2_callee_body(i):
    base = render([fn("a1", calls=["a2"], tag=1), fn("a2", tag=2)])
    ours = render([fn("a1", calls=["a2"], tag=90 + i), fn("a2", tag=2)])
    theirs = render([fn("a1", calls=["a2"], tag=1), fn("a2", tag=55 + i)])
    return base, ours, theirs, "INTERFERE"


def i3_shared_global(i):
    base = render([fn("a1", calls=["a2"], tag=1),
                   fn("a2", reads="STATE", tag=2),
                   fn("h1", writes="STATE", tag=3)], glob=True)
    ours = render([fn("a1", calls=["a2"], tag=1),
                   fn("a2", reads="STATE", tag=90 + i),
                   fn("h1", writes="STATE", tag=3)], glob=True)
    theirs = render([fn("a1", calls=["a2"], tag=1),
                     fn("a2", reads="STATE", tag=2),
                     fn("h1", writes="STATE", tag=60 + i)], glob=True)
    return base, ours, theirs, "INTERFERE"


def i4_caller(i):
    base = render([fn("a1", calls=["a2"], tag=1), fn("a2", tag=2)])
    ours = render([fn("a1", calls=["a2"], tag=1), fn("a2", tag=90 + i)])
    theirs = render([fn("a1", calls=["a2"], tag=45 + i), fn("a2", tag=2)])
    return base, ours, theirs, "INTERFERE"


def i5_callee_removed(i):
    base = render([fn("a1", calls=["a2"], tag=1), fn("a2", tag=2), fn("a3", tag=3)])
    ours = render([fn("a1", calls=["a2"], tag=90 + i), fn("a2", tag=2), fn("a3", tag=3)])
    theirs = render([fn("a1", calls=["a2"], tag=1), fn("a3", tag=3)])   # a2 deleted
    return base, ours, theirs, "INTERFERE"


def build_cases():
    cases = []
    for i in range(25):
        cases.append(safe_edit(i))
    for i in range(25):
        cases.append(safe_add(i))
    for gen in (i1_callee_sig, i2_callee_body, i3_shared_global, i4_caller,
                i5_callee_removed):
        for i in range(10):
            cases.append(gen(i))
    return cases


# --------------------------------------------------------------------------- #
# adversarial probe — the messy cases; reported separately and honestly
# --------------------------------------------------------------------------- #

def hard_name_collision():
    """Two classes share a method name 'helper'. OURS edits A.run (which calls
    self.helper); THEIRS edits B.helper. Truly SAFE, but bare-name resolution
    can't tell A.helper from B.helper -> expected FALSE POSITIVE (over-escalate)."""
    base = ("class A:\n    def run(self, x):\n        acc = 1\n"
            "        return acc + self.helper(x)\n    def helper(self, x):\n"
            "        return x + 2\n\nclass B:\n    def helper(self, x):\n        return x + 3\n")
    ours = base.replace("acc = 1", "acc = 99")
    theirs = base.replace("return x + 3", "return x + 300")
    return base, ours, theirs, "SAFE", "name-collision"


def hard_dynamic_conflict():
    """THEIRS changes a dispatcher that reaches our function via getattr — a real
    conflict with NO static edge. Without the dynamic guard this is a FALSE
    NEGATIVE; with it, it escalates (correct)."""
    base = ("def target(x):\n    return x + 1\n\n"
            "def dispatch(obj, name, x):\n    fnc = getattr(obj, name)\n    return fnc(x)\n")
    ours = base.replace("return x + 1", "return x + 100")
    theirs = base.replace("return fnc(x)", "return fnc(x, x)")
    return base, ours, theirs, "INTERFERE", "dynamic-conflict"


def hard_dynamic_safe():
    """THEIRS edits an unrelated function that happens to use getattr. Truly
    SAFE, but the dynamic guard escalates it -> expected FALSE POSITIVE. This is
    the cost of the guard: it trades precision for never missing a dynamic edge."""
    base = ("def a1(x):\n    return x + 1\n\n"
            "def dyn_unrelated(obj, name):\n    return getattr(obj, name)()\n")
    ours = base.replace("return x + 1", "return x + 100")
    theirs = base.replace("getattr(obj, name)()", "getattr(obj, name)(1)")
    return base, ours, theirs, "SAFE", "dynamic-unrelated"


def run_hard_probe():
    print("\n--- adversarial probe (messy real-world shapes) ---")
    for gen in (hard_name_collision, hard_dynamic_conflict, hard_dynamic_safe):
        base, ours, theirs, label, kind = gen()
        v = assess(base, ours, theirs)
        pred = "INTERFERE" if v.interferes else "SAFE"
        actual = label
        if pred == actual:
            tag = "correct"
        elif pred == "INTERFERE":
            tag = "FALSE POSITIVE (needless escalation — safe, costs a call)"
        else:
            tag = "FALSE NEGATIVE (missed — dangerous)"
        print(f"  {kind:18s} truth={actual:9s} pred={pred:9s} -> {tag}")
        print(f"        reason: {v.reasons[0]}")


def main():
    cases = build_cases()
    tp = tn = fp = fn_ = 0
    false_neg, false_pos = [], []
    for n, (base, ours, theirs, label) in enumerate(cases):
        v = assess(base, ours, theirs)
        pred = v.interferes
        actual = (label == "INTERFERE")
        if pred and actual:
            tp += 1
        elif not pred and not actual:
            tn += 1
        elif pred and not actual:
            fp += 1
            false_pos.append((n, v.reasons))
        else:
            fn_ += 1
            false_neg.append((n, label, v.reasons))

    total = len(cases)
    acc = (tp + tn) / total
    prec = tp / (tp + fp) if (tp + fp) else 1.0
    rec = tp / (tp + fn_) if (tp + fn_) else 1.0
    print(f"cases: {total}   (SAFE=50  INTERFERE=50)")
    print(f"confusion:  TP={tp}  TN={tn}  FP={fp}  FN={fn_}")
    print(f"accuracy={acc:.2%}  precision={prec:.2%}  recall={rec:.2%}")
    print(f"false negatives (MISSED conflicts — must be ~0): {fn_}")
    for n, label, reasons in false_neg:
        print(f"   case {n} [{label}] -> {reasons}")
    print(f"false positives (needless escalations — cheap): {fp}")
    for n, reasons in false_pos[:5]:
        print(f"   case {n} -> {reasons}")

    run_hard_probe()

    ok = (fn_ == 0)
    print("\nRESULT:", "PASS — no missed conflicts" if ok
          else f"FAIL — {fn_} missed conflicts")
    return ok


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
