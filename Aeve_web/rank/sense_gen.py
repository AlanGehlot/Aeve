"""sense_gen -- run the project dictionary BACKWARDS, and see what it kept.

    python sense_gen.py --root D:/L2D --describe ludo/dice.py::roll
    python sense_gen.py --root D:/L2D --say "the streak counter never resets"
    python sense_gen.py --root D:/L2D --roundtrip --cases l2d/cases.json
    python sense_gen.py --root D:/L2D --roundtrip --half-life 90

WHY GENERATE AT ALL, WHEN THE PRODUCT ONLY RANKS

Because a ranking score is a single number and a single number cannot tell you
WHY it was wrong. `sense_sim = 0.31` is unfalsifiable. But if the space can be
run backwards -- bag -> English -- then the representation makes a claim you
can read and disagree with, and disagreeing with it is how you find the bug.

    describe   a function's bag, spoken back as English
    say        a report, spoken back in the REPO's vocabulary
    roundtrip  describe every target, feed the description back in as if it
               were the bug report, and see where the function ranks

ROUNDTRIP IS THE ONE THAT MEANS SOMETHING. It removes the human from the loop
entirely: the query is generated from the function's own representation, so a
perfect space would rank every function first from its own description. It
cannot flatter itself the way a hand-written report can, and it needs no
labels, so it runs on any repo with no cases file at all.

Read the gap. If a function cannot be found from its OWN description, the bag
is not a description of it -- and no amount of tuning the ranker fixes a
representation that lost the thing it was representing.

THE TIME TERM

`--half-life D` is the fourth thing, and it is NOT a fourth axis -- you cannot
take a cosine between a date and a word, and mixing them makes both
meaningless. It is a change to the WEIGHT FORMULA: every line's contribution is
scaled by

    2 ** (-age_in_days / half_life)

so recently-touched lines say more about what a function currently means, and
code nobody has touched in three years says less. A bug reported today is
disproportionately in code changed recently; that is the premise behind every
bug-inducing-commit result. With no git and no half-life it is exactly 1.0 for
every line and nothing changes.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import subprocess
import sys
import time
import warnings

warnings.filterwarnings("ignore", category=SyntaxWarning)

HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.dirname(os.path.dirname(HERE)), os.path.dirname(HERE), HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)


# --------------------------------------------------------------------------- #
def line_ages(root, rel, verbose=False):
    """{lineno: age in days} from git blame, or {} when there is no git.

    `--line-porcelain` gives one `author-time <epoch>` per line, which is the
    cheapest per-line date git will give. A repo without `.git` -- L2D and
    ansible-devel are both checked out without one -- returns {} and the time
    term becomes 1.0 everywhere rather than an error.
    """
    try:
        out = subprocess.run(
            ["git", "-C", root, "blame", "--line-porcelain", "--", rel],
            capture_output=True, text=True, timeout=30, errors="replace")
        if out.returncode != 0:
            return {}
    except Exception:                                          # noqa: BLE001
        return {}
    now, ages, li = time.time(), {}, 0
    for line in out.stdout.splitlines():
        if line.startswith("author-time "):
            li += 1
            try:
                ages[li] = max(0.0, (now - float(line.split()[1])) / 86400.0)
            except Exception:                                  # noqa: BLE001
                pass
    return ages


def apply_time(sp, root, half_life, verbose=True):
    """Rescale every LINE bag by how recently that line was touched.

    Applied to the line bags only, on purpose. A function's identity is not a
    function of when it was edited -- `roll` still means rolling -- but WHICH
    LINE currently matters is very much a function of what moved recently.
    """
    if not half_life:
        return 0
    touched, files = 0, {}
    for key in sp.lines:
        rel = key.split("::", 1)[0]
        if rel not in files:
            files[rel] = line_ages(root, rel)
        ages = files[rel]
        if not ages:
            continue
        rows = []
        for li, bag in sp.lines[key]:
            f = 2.0 ** (-ages.get(li, half_life) / half_life)
            rows.append((li, {a: v * f for a, v in bag.items()}))
            touched += 1
        sp.lines[key] = rows
    if verbose:
        have = sum(1 for v in files.values() if v)
        print(f"  time: {touched:,} line(s) rescaled by 2**(-age/{half_life}d) "
              f"from git blame on {have}/{len(files)} file(s)"
              + ("   -- NO GIT HERE, the term is 1.0 everywhere and this run "
                 "is the no-time baseline" if not have else ""))
    return touched


# --------------------------------------------------------------------------- #
class Speaker:
    """Turns a bag back into words. The dictionary, read right to left."""

    def __init__(self, sp):
        self.sp = sp
        try:
            from nltk.corpus import wordnet as wn
            wn.synsets("test")
            self.wn = wn
        except Exception:                                      # noqa: BLE001
            self.wn = None

    def words_for(self, axis):
        """The English behind one axis, best word first."""
        kind, _c, name = axis.partition(":")
        if kind == "r":
            return [name[:-1] + "-" if name.endswith("~") else name]
        if self.wn is None:
            return [name.split(".")[0]]
        try:
            syn = self.wn.synset(name)
        except Exception:                                      # noqa: BLE001
            return [name.split(".")[0]]
        return [l.replace("_", " ") for l in syn.lemma_names()]

    def pos_of(self, axis):
        if not axis.startswith("s:"):
            return "r"
        parts = axis.split(".")
        return parts[-2] if len(parts) >= 2 else "n"

    def describe(self, bag, n=14, gloss=False):
        """A bag -> (sentence, [(axis, weight, words)]).

        Grouped by part of speech because that is the only structure a bag
        has -- it is unordered, so anything resembling grammar here would be
        invented rather than recovered, and inventing it would hide exactly the
        failure this tool exists to show.
        """
        top = sorted(bag.items(), key=lambda kv: -kv[1])[:n]
        rows, seen = [], set()
        buckets = {"v": [], "n": [], "a": [], "s": [], "r": []}
        for a, v in top:
            ws = self.words_for(a)
            w = next((x for x in ws if x.lower() not in seen), ws[0] if ws else "")
            if not w:
                continue
            seen.add(w.lower())
            buckets.get(self.pos_of(a), buckets["r"]).append(w)
            rows.append((a, round(v, 4), ws[:4]))
        bits = []
        if buckets["v"]:
            bits.append("does " + ", ".join(buckets["v"][:5]))
        if buckets["n"] or buckets["r"]:
            bits.append("about " + ", ".join((buckets["n"] + buckets["r"])[:7]))
        if buckets["a"] or buckets["s"]:
            bits.append("which is " + ", ".join((buckets["a"] + buckets["s"])[:4]))
        sent = "; ".join(bits) or "(nothing above the floor)"
        if gloss and self.wn is not None:
            for a, _v, _w in rows[:4]:
                if a.startswith("s:"):
                    try:
                        sent += f"\n        {a}: {self.wn.synset(a[2:]).definition()}"
                    except Exception:                          # noqa: BLE001
                        pass
        return sent, rows

    def in_repo_words(self, qbag, n=12):
        """A query bag -> the identifiers THIS REPO would use for it.

        The swap, run generatively. Every function's bag is scored against the
        query and the winning functions' distinctive words are returned, so the
        answer is drawn from the repo's own vocabulary rather than from
        English.
        """
        import sense as SN
        best = sorted(((SN._dot(qbag, b), k) for k, b in self.sp.bags.items()),
                      reverse=True)[:8]
        score = {}
        for s, k in best:
            if s <= 0:
                continue
            for a, v in self.sp.bags[k].items():
                if a.startswith("r:") and not a.endswith("~"):
                    score[a[2:]] = score.get(a[2:], 0.0) + s * v
        return sorted(score.items(), key=lambda kv: -kv[1])[:n], best


# --------------------------------------------------------------------------- #
def build(root, half_life=0, verbose=True):
    import sense as SN
    try:
        import thinking.web_locator as WL
    except Exception:                                          # noqa: BLE001
        import web_locator as WL                               # type: ignore
    sp = SN.SenseSpace(WL._web(root), root, verbose=verbose).build()
    apply_time(sp, root, half_life, verbose)
    return sp


def roundtrip(sp, speaker, keys, n_words=14, verbose=True):
    """Describe each function, then try to FIND it from its own description.

    No labels, no bug reports, no human. If the space is a faithful
    description, a function is the best answer to its own description.
    """
    import c2e_web as W
    import sense as SN
    ranks, rows = [], []
    total = len(sp.bags)
    for i, key in enumerate(keys):
        bag = sp.bags.get(key)
        if not bag:
            continue
        sent, _r = speaker.describe(bag, n=n_words)
        words = W.english_words(sent.replace(";", " ").replace(",", " "))
        q = sp.query(words)
        order = sorted(((SN._dot(q, b), k) for k, b in sp.bags.items()),
                       reverse=True)
        pos = next((j + 1 for j, (_s, k) in enumerate(order) if k == key), None)
        ranks.append(pos or total)
        rows.append({"key": key, "said": sent, "rank": pos})
        if verbose and i < 12:
            print(f"    {str(pos):>5s}/{total}  {key[:46]:46s} \"{sent[:78]}\"")
    return ranks, rows


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", required=True)
    ap.add_argument("--describe", default="", help="file.py::func, or a substring")
    ap.add_argument("--say", default="", help="speak a report in repo words")
    ap.add_argument("--roundtrip", action="store_true")
    ap.add_argument("--cases", default="", help="restrict roundtrip to these targets")
    ap.add_argument("--half-life", type=float, default=0.0,
                    help="days; recency term on the line bags. 0 = off")
    ap.add_argument("--words", type=int, default=14)
    ap.add_argument("--gloss", action="store_true")
    ap.add_argument("--out", default="")
    a = ap.parse_args()

    import sense as SN
    sp = build(a.root, a.half_life)
    sk = Speaker(sp)
    if sk.wn is None:
        print("  NOTE: no WordNet -- every sense axis will speak as its bare "
              "synset name, which makes the descriptions much worse than the "
              "representation actually is.")

    if a.describe:
        keys = [k for k in sp.bags if k == a.describe or a.describe in k]
        if not keys:
            raise SystemExit(f"  no function matching {a.describe!r}")
        for key in keys[:6]:
            sent, rows = sk.describe(sp.bags[key], n=a.words, gloss=a.gloss)
            print(f"\n  {key}\n    {sent}")
            print(f"    {'axis':30s} {'weight':>8s}  other words for it")
            for ax, v, ws in rows:
                print(f"    {ax:30s} {v:8.4f}  {', '.join(ws[:4])}")
            if sp.lines.get(key):
                print(f"    -- and line by line --")
                for li, lb in sp.lines[key][:6]:
                    s2, _r2 = sk.describe(lb, n=6)
                    print(f"      {li:5d}  {s2[:88]}")

    if a.say:
        import c2e_web as W
        words = W.english_words(a.say)
        try:
            landed = sp.web.land_english(words, only=None, hop=0.5)
        except Exception:                                      # noqa: BLE001
            landed = None
        q = sp.query(words, landed=landed)
        got, best = sk.in_repo_words(q)
        print(f"\n  you said : {a.say}")
        print(f"  this repo would say it with:")
        print("    " + ", ".join(f"{w}" for w, _s in got))
        print(f"\n  and it would look in:")
        for s, k in best[:6]:
            print(f"    {s:6.3f}  {k}")
        sent, _r = sk.describe(q, n=a.words)
        print(f"\n  what the space heard: {sent}")

    if a.roundtrip:
        keys = list(sp.bags)
        if a.cases:
            cs = json.load(open(a.cases, encoding="utf-8"))
            cs = cs.get("cases", cs) if isinstance(cs, dict) else cs
            keys = [f"{(c.get('file') or '').replace(chr(92), '/')}::"
                    f"{c.get('qname')}" for c in cs]
        print(f"\n  ROUNDTRIP -- can a function be found from its OWN "
              f"description?\n  ({len(keys)} function(s) against "
              f"{len(sp.bags)} candidates)\n")
        ranks, rows = roundtrip(sp, sk, keys, a.words)
        if ranks:
            n = len(sp.bags)
            print(f"\n    median rank      {statistics.median(ranks):.0f} of {n}"
                  f"      (random would be ~{n // 2})")
            for k in (1, 5, 10, 20):
                print(f"    found at top {k:<3d} {sum(1 for r in ranks if r <= k)}"
                      f"/{len(ranks)}")
            print(f"""
    A function that cannot be found from its own description is one the bag
    did not describe. That is a REPRESENTATION failure and no ranking weight
    reaches it -- unlike a low score against a human bug report, which could
    always be the report's fault.""")
        if a.out:
            json.dump(rows, open(a.out, "w", encoding="utf-8"), indent=1)
            print(f"\n  wrote {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
