"""ConceptNet 5.7, English edges, as a bridge from report English into code.

WHAT IT IS. 3,423,004 English<->English assertions, sliced from the 34M-edge
dump. Each edge is (relation, start, end, weight).

THE RULE THAT MAKES IT SAFE is the one `land_english` already applies to
WordNet: keep only expansions THIS REPOSITORY SPEAKS, and prefer the ones the
named component speaks. ConceptNet will happily tell you `human` is found at a
church; that is true and useless. Filtering against the corpus is what turns a
commonsense graph into a code-search bridge.

WHAT IT KNOWS AND DOES NOT. Measured on the words that failed:

    bot       -> robot, bots, larva, aimbot, botnet, botherder    (NOT `ai`)
    hang      -> noose, death, suspend, rope                      (NOT a loop)
    circular  -> round, plate, ring, circle                       (NOT a graph)
    index     -> publication, finger, list, scale                 (NOT `pos`)

ConceptNet carries the everyday sense of a word. `bot` as a computer-controlled
player, `hang` as an unterminating loop and `index` as a buffer offset are
software senses, and those are exactly the ones it does not have. Its morphology
(`FormOf`, `DerivedFrom`) is real and useful; its commonsense is aimed
elsewhere. Measure before believing.
"""
from __future__ import annotations

import gzip
import json
import os
import pickle
from collections import defaultdict

#: How much each relation counts. Morphology first -- `bots`/`bot` and
#: `capture`/`captured` are facts about the language and always safe.
#: Commonsense relations are discounted; `Antonym` is dropped outright, since
#: "not X" is the one expansion that must never look like X.
REL_W = {
    "FormOf": 1.0, "Synonym": 1.0, "SimilarTo": 0.9, "DerivedFrom": 0.8,
    "EtymologicallyRelatedTo": 0.4, "IsA": 0.6, "PartOf": 0.6, "MannerOf": 0.6,
    "Causes": 0.5, "UsedFor": 0.5, "CapableOf": 0.5, "HasSubevent": 0.4,
    "HasPrerequisite": 0.4, "HasProperty": 0.4, "RelatedTo": 0.4,
    "AtLocation": 0.25, "HasContext": 0.25, "ReceivesAction": 0.4,
    "MotivatedByGoal": 0.3, "HasA": 0.3, "DefinedAs": 0.8,
}
DROP = {"Antonym", "DistinctFrom", "NotCapableOf", "NotHasProperty",
        "NotUsedFor", "ExternalURL", "dbpedia"}


def _term(uri):
    """/c/en/bot/n/wn/animal -> bot.  Multi-word terms are dropped: `bot` can
    match a code token, `body_mass_index` cannot."""
    p = uri.split("/")
    if len(p) < 4 or p[1] != "c" or p[2] != "en":
        return ""
    t = p[3]
    return t if t.isalpha() else ""


TIGHT = {"FormOf", "Synonym", "SimilarTo", "DerivedFrom", "IsA", "MannerOf",
         "PartOf", "DefinedAs"}


def load(path, keep=None, cache=None, rels=None):
    """-> {term: {other: strength}}. `keep` restricts to edges touching a term
    you care about, which is the difference between 200 MB of graph and 20."""
    if cache and os.path.isfile(cache):
        with open(cache, "rb") as f:
            return pickle.load(f)
    out = defaultdict(dict)
    with gzip.open(path, "rt", encoding="utf-8", errors="replace") as f:
        for line in f:
            q = line.split("\t")
            if len(q) < 5:
                continue
            rel = q[1].rsplit("/", 1)[-1]
            if rel in DROP:
                continue
            if rels is not None and rel not in rels:
                continue
            rw = REL_W.get(rel)
            if not rw:
                continue
            a, b = _term(q[2]), _term(q[3])
            if not a or not b or a == b:
                continue
            if keep is not None and a not in keep and b not in keep:
                continue
            try:
                w = float(json.loads(q[4]).get("weight", 1.0))
            except Exception:                                  # noqa: BLE001
                w = 1.0
            s = rw * min(1.0, w / 2.0)
            if s > out[a].get(b, 0.0):
                out[a][b] = s
            if s > out[b].get(a, 0.0):
                out[b][a] = s
    out = {k: v for k, v in out.items()}
    if cache:
        with open(cache, "wb") as f:
            pickle.dump(out, f, 4)
    return out


def bridge(net, word, k=12):
    """The k strongest neighbours of one word. No corpus filtering here --
    the caller does that, because only the caller knows the scope.

    `top()` IS A SLICE, NOT A SORT. A flat `cn_index.Net` stores each term's
    neighbours already ordered by weight, so asking it for the best k reads k
    entries instead of decoding every neighbour and sorting them. On a hub
    word that is the difference between a handful of reads and a few hundred.
    A plain dict has no `top`, so it takes the path below unchanged.
    """
    top = getattr(net, "top", None)
    if top is not None:
        return dict(top(word, k))
    n = net.get(word)
    if not n:
        return {}
    return dict(sorted(n.items(), key=lambda kv: -kv[1])[:k])
