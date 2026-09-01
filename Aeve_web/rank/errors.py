"""errors -- the failure policy. Nothing here degrades quietly.

WHY THIS FILE EXISTS

All 345 entries of `dataset_all_intents.json` held the same one-operation stub,
`def process(x): return x`. Nothing raised. `extract_symbolic_paths` returned a
short path, the scorer matched it against every candidate, the tuner fitted
weights to the result, and the README reported Hit@k figures for a "structural"
layer that had been fed a constant. Every stage behaved exactly as written; not
one of them was willing to say "this input is wrong".

So the rule for this package is: a wrong answer is worse than no answer.

THE TWO CLASSES, AND WHY THEY ARE NOT THE SAME

  DataError / FlowError -- a CONTRACT violation. The dataset is malformed, an
  intent is missing, a model reply does not match the schema, a target
  function cannot be found. These are things we control and they raise
  immediately. There is no sensible default for a missing target: scoring it as
  a miss would silently understate the ranker, and skipping it would silently
  shrink the denominator. Both have already happened in this project.

  Tally -- ENVIRONMENT noise we do not control. A repository contains files
  that do not parse; that is a fact about the repository, not a bug, and
  aborting a 350-case run over one of them is useless. So they are counted, the
  count is printed, and a THRESHOLD turns "a few files are odd" into "something
  is systematically wrong" -- 2% of a corpus failing to parse is normal, 40% of
  it means the wrong parser, the wrong language, or the wrong directory, and
  that must stop the run rather than quietly halve the corpus.

The difference is whether the thing that went wrong could make a NUMBER wrong
without anyone noticing. If it could, it raises.
"""
from __future__ import annotations


class RankError(Exception):
    """Base for every contract violation in this package."""


class DataError(RankError):
    """The dataset, the cache, or the corpus is not what it claims to be."""


class FlowError(RankError):
    """A model-produced flow does not satisfy the schema, or is degenerate.

    Carries `case` and `hint` so the regeneration loop can feed the exact
    complaint back to the model instead of retrying the identical prompt.
    """

    def __init__(self, message, case=None, hint=""):
        super().__init__(message)
        self.case = case
        self.hint = hint or message


class Tally:
    """Count tolerated anomalies; raise when they stop being anomalies.

    `limit` is a FRACTION of `total`, not a count, because the same absolute
    number means different things in a 20-case run and a 350-case one.
    """

    def __init__(self, name: str, limit: float = 0.02, hint: str = ""):
        self.name = name
        self.limit = limit
        self.hint = hint
        self.n = 0
        self.total = 0
        self.examples = []

    def seen(self, ok: bool, what: str = ""):
        self.total += 1
        if not ok:
            self.n += 1
            if len(self.examples) < 5 and what:
                self.examples.append(what)
        return ok

    @property
    def frac(self) -> float:
        return self.n / self.total if self.total else 0.0

    def check(self):
        if self.total and self.frac > self.limit:
            hint = self.hint or ("This is no longer noise -- something is "
                                 "systematically wrong with the input.")
            raise DataError(
                f"{self.name}: {self.n}/{self.total} ({100 * self.frac:.1f}%) "
                f"exceeds the {100 * self.limit:.0f}% tolerance.\n"
                f"  examples: {', '.join(self.examples[:3])}\n"
                f"  {hint}")
        return self

    def line(self) -> str:
        if not self.total:
            return f"  {self.name}: nothing seen"
        mark = "" if self.frac <= self.limit else "   <-- OVER TOLERANCE"
        return (f"  {self.name}: {self.n}/{self.total} "
                f"({100 * self.frac:.1f}%, tolerance "
                f"{100 * self.limit:.0f}%){mark}")


def require(condition, message, cls=DataError):
    """Assert that survives -O. The checks here are the point of the file."""
    if not condition:
        raise cls(message)
