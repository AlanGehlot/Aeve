"""
plant_bugs — inject known bugs into a repo and emit ground-truth eval cases.

Finds real functions by AST pattern, mutates them, and writes cases.json with a
VAGUE user-voice symptom for each — the kind of report an actual user files, not
a description of the code.

NO GROUND-TRUTH LEAKAGE. The symptom and the HyDE hypotheses are generated from
the component/function NAME and the bug KIND only. Nothing is derived from the
mutated line, the surrounding code, or the file's contents. If the queries were
built from the code they are supposed to find, every recall number would be a
measurement of nothing.

    python plant_bugs.py D:\\ha_core --n 20 --out cases.json
    python plant_bugs.py D:\\ha_core --revert          # git checkout the files

Reverting uses git, so run it on a clean checkout: the planted edits are exactly
what `git diff` shows afterwards.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import random
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from code2english import split_identifier, walk_python  # noqa: E402

MANIFEST = ".planted_bugs.json"


# --------------------------------------------------------------------------- #
# Bug shapes. Each finds a site with AST, then rewrites that ONE line textually
# so the rest of the file is untouched and `git diff` stays readable.
# --------------------------------------------------------------------------- #
def _line(src_lines, node):
    return src_lines[node.lineno - 1]


def find_invert_none(tree, lines):
    for n in ast.walk(tree):
        if isinstance(n, ast.Compare) and len(n.ops) == 1 \
                and isinstance(n.ops[0], (ast.Is, ast.IsNot)) \
                and isinstance(n.comparators[0], ast.Constant) \
                and n.comparators[0].value is None:
            ln = _line(lines, n)
            if isinstance(n.ops[0], ast.IsNot) and " is not None" in ln:
                return n.lineno, ln, ln.replace(" is not None", " is None", 1)
            if isinstance(n.ops[0], ast.Is) and " is None" in ln:
                return n.lineno, ln, ln.replace(" is None", " is not None", 1)
    return None


def find_bool_flip(tree, lines):
    for n in ast.walk(tree):
        if isinstance(n, ast.Return) and isinstance(n.value, ast.Constant) \
                and n.value.value is True:
            ln = _line(lines, n)
            if "return True" in ln:
                return n.lineno, ln, ln.replace("return True", "return False", 1)
    return None


def find_key_swap(tree, lines):
    """`d.get("a")` -> `d.get("b")` using another string key from the same file."""
    keys = [n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)
            and n.value.isidentifier() and 2 < len(n.value) < 20]
    uniq = sorted(set(keys))
    if len(uniq) < 2:
        return None
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) \
                and n.func.attr == "get" and n.args \
                and isinstance(n.args[0], ast.Constant) \
                and isinstance(n.args[0].value, str):
            cur = n.args[0].value
            other = next((k for k in uniq if k != cur), None)
            if not other:
                continue
            ln = _line(lines, n)
            if f'"{cur}"' in ln:
                return n.lineno, ln, ln.replace(f'"{cur}"', f'"{other}"', 1)
    return None


def find_except_swap(tree, lines):
    for n in ast.walk(tree):
        if isinstance(n, ast.ExceptHandler) and isinstance(n.type, ast.Name):
            ln = _line(lines, n)
            cur = n.type.id
            if cur in ("ValueError", "KeyError", "TypeError", "IndexError") \
                    and cur in ln:
                other = "IndexError" if cur != "IndexError" else "TypeError"
                return n.lineno, ln, ln.replace(cur, other, 1)
    return None


def find_off_by_one(tree, lines):
    for n in ast.walk(tree):
        if isinstance(n, ast.Compare) and len(n.ops) == 1 \
                and isinstance(n.ops[0], (ast.Lt, ast.Gt)):
            ln = _line(lines, n)
            if isinstance(n.ops[0], ast.Lt) and " < " in ln:
                return n.lineno, ln, ln.replace(" < ", " <= ", 1)
            if isinstance(n.ops[0], ast.Gt) and " > " in ln:
                return n.lineno, ln, ln.replace(" > ", " >= ", 1)
    return None


def find_drop_await(tree, lines):
    for n in ast.walk(tree):
        if isinstance(n, ast.Await):
            ln = _line(lines, n)
            if "await " in ln:
                return n.lineno, ln, ln.replace("await ", "", 1)
    return None


def find_arith_flip(tree, lines):
    for n in ast.walk(tree):
        if isinstance(n, ast.BinOp) and isinstance(n.op, (ast.Add, ast.Sub)):
            ln = _line(lines, n)
            if isinstance(n.op, ast.Add) and " + 1" in ln:
                return n.lineno, ln, ln.replace(" + 1", " - 1", 1)
            if isinstance(n.op, ast.Sub) and " - 1" in ln:
                return n.lineno, ln, ln.replace(" - 1", " + 1", 1)
    return None


#: (kind, finder, symptom template). The templates are deliberately vague and in
#: the user's voice -- "it does nothing", "wrong value" -- never "line 412 has an
#: inverted None check". A symptom that names the defect is not a test.
SHAPES = [
    ("boolean_flipped", find_bool_flip,
     "{feat} on my {comp} always reports off. It never shows as enabled no "
     "matter what I do."),
]

#: Shape hypotheses for the retriever. Generated from the bug KIND and the
#: feature NAME only -- never from the planted code.
#: The OBSERVABLE effect, with no reference to the code. Everything else is
#: built around this, so the styles differ only in how much the reporter knows.
#: How a user describes the EFFECT, several ways per bug kind.
#:
#: WHY THERE ARE VARIANTS AT ALL. There used to be exactly one sentence per
#: kind, so twenty cases produced seven distinct effect phrasings, every run,
#: forever. Everything downstream then got tuned against those seven strings --
#: `make_plans.EFFECT_TERMS` literally keys on substrings of them ("nothing is
#: configured", "off by one"), and `llm_expand` is a lookup table for the exact
#: sentences they produce. A pipeline can score well on that without being able
#: to find a bug, and no amount of re-running reveals it, because re-running
#: draws the same seven sentences.
#:
#: Index 0 is the original wording, so `--phrasing legacy` reproduces every
#: earlier run exactly. `--phrasing varied` picks per case from the whole list,
#: which is the held-out test: same bug kinds, words nothing was tuned on.
BEHAVIOUR = {
    "inverted_none_guard": [
        "behaves as if nothing is configured, even though it definitely is",
        "acts like it was never set up, but it is set up",
        "keeps falling back to the default like my settings are ignored",
        "comes up empty every time even though everything is connected",
    ],
    "boolean_flipped": [
        "always reports off and never shows as enabled no matter what I do",
        "shows the opposite of what is actually happening",
        "says inactive when the thing is clearly running",
        "the state is backwards from reality",
    ],
    "wrong_dict_key": [
        "is showing some other setting instead of the right one",
        "displays a value that belongs to a different field",
        "the reading it shows is for the wrong property",
        "picks up the wrong attribute and shows that instead",
    ],
    "off_by_one": [
        "is off by one - it includes one extra item, or skips the boundary one",
        "the last entry is missing from what it gives me",
        "returns one row too many every time",
        "drops the first result and I never see it",
    ],
    "missing_await": [
        "returns immediately and the value looks wrong, like an object instead "
        "of a real result",
        "gives me back something unusable instead of the actual data",
        "finishes far too fast and hands back nothing meaningful",
        "the result is some internal thing rather than the value I expect",
    ],
    "wrong_exception": [
        "crashes instead of handling the problem, I get an unhandled error in "
        "the log",
        "throws a traceback instead of failing quietly",
        "blows up when the device is unreachable rather than retrying",
        "an error escapes and takes the whole thing down",
    ],
    "arithmetic_flipped": [
        "is out by one in the wrong direction",
        "the timing is shifted the opposite way from what it should be",
        "the offset is applied backwards",
        "everything lands earlier than it should instead of later",
    ],
}

#: Words that describe HOW a thing is implemented, not what the user sees. A
#: reporter says "BLU TRV", never "RpcBluTrvBinarySensor".
_IMPL = {"rpc", "block", "rest", "sleeping", "base", "abstract", "generic",
         "entity", "coordinator", "description", "mixin", "helper"}


def user_nouns(path: str, qname: str) -> tuple:
    """(platform, product) as a USER would name them -- derived from the file
    and class, with implementation words stripped.

    `shelly/binary_sensor.py::RpcBluTrvBinarySensor` -> ("binary sensor",
    "blu trv"). The platform is what Home Assistant shows in the UI and the
    product is the device model on the box; both are things a reporter can see.
    `Rpc` is not, so it goes.
    """
    plat = split_identifier(os.path.splitext(os.path.basename(path))[0])
    pset = set(plat.split())
    cls = qname.rsplit(".", 1)[0] if "." in qname else ""
    words = [w for w in split_identifier(cls).split()
             if w not in pset and w not in _IMPL and len(w) > 1]
    return plat.replace("init", "").strip(), " ".join(words)


def symptom_styles(kind: str, comp: str, feat: str, path: str,
                   qname: str, rng=None) -> dict:
    """The same bug as four different reporters would describe it.

    One phrasing is a bet on how articulate the user is, and the bet was bad:
    the old template said "the init value on my shelly is wrong", which names a
    CODE IDENTIFIER no user has ever typed and omits the platform every user
    stares at. Wrong in both directions at once.

    So generate the range and measure across it. What the numbers then show is
    not one score but how much articulacy the system needs -- which is the
    honest question, since you never know which kind of report you will get.
    """
    plat, prod = user_nouns(path, qname)
    _b = BEHAVIOUR.get(kind) or ["is not working properly"]
    what = _b[0] if rng is None else rng.choice(_b)
    thing = " ".join(x for x in (prod, plat) if x) or "integration"
    return {
        # names the function -- a maintainer's report, most informative
        "dev": f"In {comp}/{os.path.basename(path)}, {feat} {what}.",
        # names what the UI shows -- the common case
        "user": f"My {comp} {thing} {what}.",
        # names only the product and the effect -- a terse report
        "vague": f"my {comp} {what}",
        # the original: names the function but not the observable
        "terse": f"{feat} on my {comp} {what}.",
    }


def qname_leak(text: str, qname: str, path: str = "") -> list:
    """The words of `qname` that this symptom hands the retriever for free.

    ARCH #2 — THE EVAL AND THE SYSTEM SHARED AN ASSUMPTION, SO THE EVAL COULD
    NOT FALSIFY IT.

    The `terse` style is literally f"{feat} on my {comp} {what}" -- the
    function's own name, in the query, as words. Recall@1 of 45% was therefore
    measuring a tautology: the retriever was asked to find `async_setup_entry`
    given a sentence containing "async setup entry". Every architectural
    decision in this codebase was steered by that number for days.

    This is worse than a bug because a bug is detectable. The harness was
    written by the same reasoning as the system, so it is blind in exactly the
    places the system is blind, and no amount of running it harder reveals
    that. The only defence is a mechanical one: compute the overlap, record it
    in the case file, and make the harness say it out loud on every run.

    Returns the qname words the symptom contains that a reporter could not
    have known. Words the FILE PATH also supplies are excluded -- a user really
    does say "binary sensor" for `binary_sensor.py`, and calling that a leak
    would forbid the one phrasing that is actually realistic.
    """
    tw = set(split_identifier(text.lower()).split()) | set(
        re.findall(r"[a-z]+", text.lower()))
    qw = set(split_identifier(qname).split())
    # Words the PATH also supplies are not leaks. `binary_sensor.py` makes
    # "binary sensor" something a user genuinely says -- it is on the screen in
    # front of them -- and counting it as collusion would outlaw the only
    # phrasing that is actually realistic. What is left is the part of the
    # function's name that exists nowhere a reporter can see.
    pw = set(split_identifier(
        os.path.splitext(path)[0].replace("/", " ").replace("\\", " ")
    ).split()) if path else set()
    return sorted(w for w in (qw & tw) if len(w) > 2 and w not in pw)


#: REMOVED 2026-08-28. This was a dict of code-shaped hypotheses interpolated
#: with the TARGET'S OWN FUNCTION NAME:
#:
#:     "queries": [h.format(feat=split_identifier(fn.name)) for h in HYDE[kind]]
#:
#: c2e_eval fed those straight to the vector and lexical rankers, in every
#: --style, so 20 of 20 cases handed the answer to the thing being measured.
#: A `vague` run printed "blind: no symptom contains a word of its target
#: function name" while the name went in through `queries`.
#:
#: It is not merely a leak, it is an input that cannot exist. A user reporting
#: "my music player's shuffle button does nothing" cannot produce "a function
#: shuffle taking self: its purpose: Boolean if shuffle is enabled". They do
#: not know the function exists. Every recall number this project produced,
#: going back before the harness was rewritten, described a system being handed
#: the answer.
#:
#: HyDE itself is legitimate: give a MODEL the symptom, let it write a
#: hypothetical function, embed that. The model never sees the target. That
#: belongs in the `--plans` slot, generated from the symptom, and has never
#: been built. What lived here was HyDE with the answer key substituted for the
#: model, which is the same shape and the opposite epistemics.


def component_of(path: str) -> str:
    m = re.search(r"components[\\/]([^\\/]+)", path.replace("\\", "/"))
    return split_identifier(m.group(1)) if m else \
        split_identifier(os.path.basename(os.path.dirname(path)))


def plant(root: str, n: int, seed: int, skip_tests: bool = True,
          varied: bool = True):
    rng = random.Random(seed)
    files = [f for f in walk_python(root)
             if not skip_tests or ("test" not in f.replace("\\", "/").lower())]
    rng.shuffle(files)

    planted, per_kind = [], {k: 0 for k, _, _ in SHAPES}
    quota = max(1, n // len(SHAPES) + 1)

    for path in files:
        if len(planted) >= n:
            break
        try:
            src = open(path, "r", encoding="utf-8").read()
            tree = ast.parse(src)
        except Exception:
            continue
        lines = src.split("\n")

        for fn in [x for x in ast.walk(tree)
                   if isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef))]:
            if len(planted) >= n:
                break
            qname = fn.name
            for parent in ast.walk(tree):
                if isinstance(parent, ast.ClassDef) and fn in parent.body:
                    qname = f"{parent.name}.{fn.name}"
            for kind, finder, template in SHAPES:
                if per_kind[kind] >= quota:
                    continue
                hit = finder(fn, lines)
                if not hit:
                    continue
                lineno, before, after = hit
                if before == after:
                    continue
                lines[lineno - 1] = after
                open(path, "w", encoding="utf-8", newline="\n").write(
                    "\n".join(lines))
                comp = component_of(path)
                feat = split_identifier(fn.name) or "it"
                styles = symptom_styles(kind, comp, feat, path, qname,
                                        rng=rng if varied else None)
                planted.append({
                    "kind": kind,
                    "symptom": template.format(comp=comp, feat=feat),
                    "symptoms": styles,
                    # Recorded per style so a run can never quietly report a
                    # tautology as a score. c2e_eval reads this and says it.
                    "leaks": {k: qname_leak(v, qname, path)
                              for k, v in styles.items()},
                    "file": os.path.relpath(path, root).replace("\\", "/"),
                    "qname": qname,
                    "line": lineno,
                    "before": before.strip()[:120],
                    "after": after.strip()[:120],
                })
                per_kind[kind] += 1
                break
            else:
                continue
            break
    return planted


def revert(root: str):
    man = os.path.join(root, MANIFEST)
    if not os.path.exists(man):
        print(f"no {MANIFEST} in {root}; nothing to revert")
        return
    cases = json.load(open(man, encoding="utf-8"))
    paths = sorted({c["file"] for c in cases})
    r = subprocess.run(["git", "-C", root, "checkout", "--"] + paths,
                       capture_output=True, text=True)
    print(r.stdout or r.stderr or f"reverted {len(paths)} file(s)")
    os.remove(man)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("root")
    p.add_argument("--n", type=int, default=20)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--phrasing", choices=("legacy", "varied"),
                   default="legacy",
                   help="legacy = the single original sentence per bug kind, "
                        "which every earlier run used and which make_plans and "
                        "llm_expand were written against. varied = pick from "
                        "several wordings, so the phrasing is held out too.")
    p.add_argument("--out", default="cases.json")
    p.add_argument("--revert", action="store_true")
    p.add_argument("--include-tests", action="store_true")
    p.add_argument("--force", action="store_true",
                   help="revert a leftover plant and re-plant")
    a = p.parse_args()

    if a.revert:
        return revert(a.root)

    if os.path.exists(os.path.join(a.root, MANIFEST)):
        if not a.force:
            print(f"{MANIFEST} already exists — the repo still holds a previous "
                  f"plant. Revert first:\n"
                  f"    python plant_bugs.py {a.root} --revert\n"
                  f"or pass --force to revert and re-plant in one step.")
            return
        # An interrupted run leaves the manifest behind and every later run
        # refuses. Reverting first is always the right recovery -- planting on
        # top of an existing plant would corrupt the ground truth.
        print("--force: reverting the previous plant first")
        revert(a.root)

    cases = plant(a.root, a.n, a.seed, skip_tests=not a.include_tests,
                  varied=(a.phrasing == "varied"))
    json.dump(cases, open(os.path.join(a.root, MANIFEST), "w",
                          encoding="utf-8"), indent=1)
    json.dump(cases, open(a.out, "w", encoding="utf-8"), indent=1)

    print(f"planted {len(cases)} bug(s) -> {a.out}\n")
    by = {}
    for c in cases:
        by.setdefault(c["kind"], []).append(c)
    for kind, group in by.items():
        print(f"  {kind:<22} {len(group)}")
        for c in group[:2]:
            print(f"      {c['file']}:{c['line']}  {c['qname']}")
            print(f"        - {c['before']}")
            print(f"        + {c['after']}")
    print(f"\nrevert with:  python plant_bugs.py {a.root} --revert")


if __name__ == "__main__":
    main()
