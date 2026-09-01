"""holdout_symptoms — rewrite an eval's symptoms in words nothing was tuned on.

WHY THIS EXISTS

Every number measured on `c2e_web` so far comes from `plant_bugs.BEHAVIOUR`:
28 sentences, 4 per bug kind. An audit found that 62% of a hand-written
lexicon I had added were words drawn from exactly those sentences, and two
phrase->code-shape tables (`SHAPE`, `INTENT`) keyed on their substrings
verbatim. Both are deleted now, and the English->token bridge is derived from
the repo instead. But "it is derived" is a claim, and the way to test a claim
is to change the words and see whether the number moves.

So this file carries a SECOND phrasing table, written from the bug kinds
alone and deliberately sharing as little vocabulary as possible with
`BEHAVIOUR`: where it says "crashes ... unhandled error", this says "the whole
run stops dead"; where it says "off by one ... skips the boundary", this says
"one item at the edge is always wrong". No sentence here names a construct, an
operator, a keyword or an identifier -- they are what a person would write in
a bug report, and nothing more.

DISCIPLINE

These were written BEFORE the holdout run and are not to be edited after
seeing its result. Tuning them to recover a lost case would make this table
the same kind of artefact as the one it exists to test.
"""
import json
import os
import re
import random
import sys

#: The user's voice, second edition. Four per kind, none of them a
#: reformulation of the corresponding `plant_bugs.BEHAVIOUR` entry.
FRESH = {
    "inverted_none_guard": [
        "ignores what I put in and carries on with whatever it had before",
        "my saved choices never seem to take effect",
        "it behaves as though I left the box blank when I did not",
        "whatever I enter, nothing downstream reflects it",
    ],
    "boolean_flipped": [
        "the indicator reads the wrong way round",
        "it tells me one thing while the hardware plainly does another",
        "green where it should be red, and red where it should be green",
        "what it claims disagrees with what I can see with my own eyes",
    ],
    "wrong_dict_key": [
        "the figure on screen belongs to something else entirely",
        "it quotes me a number from a different item",
        "the label and the value underneath it do not match",
        "I am being shown a measurement I did not ask for",
    ],
    "off_by_one": [
        "one item at the very edge is always wrong",
        "the tally disagrees with what I can count myself",
        "something at the beginning or the end goes astray",
        "the total is never quite right, always neighbouring",
    ],
    "missing_await": [
        "it answers before it could possibly have finished",
        "I get a placeholder where the real answer should be",
        "the reply arrives instantly and holds nothing I can use",
        "what comes back is a wrapper around the thing, not the thing",
    ],
    "wrong_exception": [
        "one bad input and the whole run stops dead",
        "instead of recovering it simply gives up",
        "a small failure turns into a total failure",
        "it falls over where I would expect it to carry on",
    ],
    "arithmetic_flipped": [
        "the adjustment goes the wrong way",
        "it moves in the reverse direction to the one I asked for",
        "the sums come out mirrored",
        "correcting it makes it worse by the same amount again",
    ],
}


def component_of(path):
    """The name a person would use for this part of the product.

    THE SAME RULE `plant_bugs` USES: the file's immediate parent directory.

    The first version of this function stripped `plugins`, `module_utils`,
    `modules`, `utils` and `core` as "packaging words". In ansible those ARE
    the component names, so every one of these collapsed to the repository
    itself:

        lib/ansible/plugins/list.py        -> ansible
        lib/ansible/module_utils/basic.py  -> ansible
        lib/ansible/modules/file.py        -> ansible

    Five of the six held-out failures were then asking "my ansible ...", a
    word naming all 1825 files. That is not a hard question, it is an
    unanswerable one, and it made the held-out arm look worse than the control
    for a reason that had nothing to do with the wording -- which was the only
    thing this file exists to vary.
    """
    p = path.replace("\\", "/")
    m = re.search(r"components/([^/]+)", p)
    if m:
        return m.group(1).replace("_", " ")
    parent = os.path.basename(os.path.dirname(p))
    if parent:
        return parent.replace("_", " ")
    return os.path.basename(p)[:-3].replace("_", " ")


def main():
    src, dst, seed = sys.argv[1], sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 5
    cases = json.load(open(src, encoding="utf-8"))
    if isinstance(cases, dict):
        cases = cases.get("cases", cases)
    rng = random.Random(seed)
    n = 0
    for c in cases:
        kind = c.get("kind")
        variants = FRESH.get(kind)
        if not variants:
            continue
        comp = component_of(c.get("file") or "")
        what = rng.choice(variants)
        fresh = f"my {comp} {what}"
        c["symptoms"] = dict(c.get("symptoms") or {})
        c["symptoms"]["vague"] = fresh
        c["symptom"] = fresh
        n += 1
    json.dump(cases, open(dst, "w", encoding="utf-8"), indent=1)
    print(f"rewrote {n} symptom(s) in held-out wording -> {dst}")
    for c in cases[:6]:
        print(f"   {c['kind']:20s} {c['symptom']}")


if __name__ == "__main__":
    sys.exit(main())
