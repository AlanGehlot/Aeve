"""CAN WE TELL, BEFORE WE KNOW THE ANSWER, WHETHER THE BRIDGE CAN WORK?

Everything here is computed from the REPORT and the REPOSITORY only. It never
looks at which function is the answer, so it can be run on a real bug report
where nobody knows the answer yet.

FOUR BLIND SIGNALS PER REPORT WORD

  direct     the repository already speaks this word (as a token or a piece).
             Nothing needs bridging.
  known      ConceptNet has the word at all.
  survivors  how many of its neighbours the repository speaks. This is the one
             that matters: an expansion the corpus does not contain is deleted
             by rule two, so a word whose every neighbour dies contributed
             nothing, and we know that WITHOUT knowing the answer.
  sense_gap  ConceptNet tags the word with a software context
             (`computing`, `programming`, `video_games`, `databases`) via
             /r/HasContext, but none of the surviving neighbours reach the
             corpus. That is the signature of "the word has a software sense
             and ConceptNet does not carry its edges" -- `bot` is tagged
             `computing` and `video_games` and still only offers robot, larva
             and botnet.

WHAT IT CANNOT DO. It cannot tell you the bridge landed the RIGHT thing -- only
whether anything survived to land at all. A report whose words all resolve into
the corpus can still resolve into the wrong corner. This is a NECESSARY
condition, not a sufficient one, and it is worth having because the failures it
predicts are unrecoverable: no weighting downstream can use evidence that was
never admitted.
"""
from __future__ import annotations

import gzip
from collections import defaultdict

SOFTWARE = {"computing", "programming", "video_games", "databases", "software",
            "internet", "computer_science", "mathematics", "graph_theory",
            "cryptography", "networking", "electronics"}


def contexts(path, want):
    """word -> its /r/HasContext tags. The domain metadata, read once."""
    ctx = defaultdict(set)
    with gzip.open(path, "rt", encoding="utf-8", errors="replace") as f:
        for line in f:
            q = line.split("\t")
            if len(q) < 4 or not q[1].endswith("/HasContext"):
                continue
            a = q[2].split("/")[3] if len(q[2].split("/")) > 3 else ""
            b = q[3].split("/")[3] if len(q[3].split("/")) > 3 else ""
            if a in want:
                ctx[a].add(b)
            if b in want:
                ctx[b].add(a)
    return dict(ctx)


def report(words, net, spoken, ctx, stem, k=20):
    """-> per-word rows and a case-level verdict. `spoken` is the set of words
    the repository speaks (tokens, identifier pieces, and their stems)."""
    rows = []
    for w in words:
        w = w.lower()
        if len(w) < 3:
            continue
        nb = net.get(w) or {}
        top = sorted(nb.items(), key=lambda kv: -kv[1])[:k]
        surv = [t for t, _s in top if t in spoken or stem(t) in spoken]
        tags = ctx.get(w, set())
        rows.append(dict(
            word=w,
            direct=(w in spoken or stem(w) in spoken),
            known=bool(nb),
            n_nb=len(nb),
            survivors=surv,
            sw_tag=sorted(tags & SOFTWARE),
            sense_gap=bool(tags & SOFTWARE) and not surv,
        ))
    n = max(1, len(rows))
    reach = sum(1 for r in rows if r["direct"] or r["survivors"])
    return rows, dict(
        words=n,
        reached=reach,
        reach_frac=reach / n,
        bridged=sum(1 for r in rows if not r["direct"] and r["survivors"]),
        dead=[r["word"] for r in rows if not r["direct"] and not r["survivors"]],
        sense_gaps=[r["word"] for r in rows if r["sense_gap"]],
    )
