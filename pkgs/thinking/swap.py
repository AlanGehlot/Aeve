"""SWAP THE QUERY INTO THE PROJECT'S WORDS, THEN MAKE SEVERAL OF THEM.

What the engine does today is take the report apart and never put it back:
every word is mapped to project tokens independently and poured into one bag,
so "the streak counter never resets" becomes the union of everything reachable
from `streak`, from `counter` and from `reset`, and nothing asks whether those
three belong together.

This keeps the query assembled. Each report word gets a short list of things it
could BE in this project; a query is one choice per word; several choices give
several queries. Each is then run on its own and the results fused, so a
combination that makes sense can win without being averaged into the ones that
do not.

    "humans and bots"   ->   [is_human, ai]        <- one query
                             [is_human, ai_passive] <- another
                             [players,  ai]         <- another

WHY FUSE BY MAX. A function that scores well under ANY plausible reading of the
report is a candidate. Summing would reward functions that score mediocre under
all of them, which is the same length-bias failure one level up.
"""
from __future__ import annotations

from collections import OrderedDict


def _usable(web, word, ident):
    """A SWAP IS A WORD, NOT A SENTENCE.

    `whole['caught']` contains `test_raw_block_syntax_error_caught_by_linter`.
    It is a true containment and a useless swap: the report said one word and
    this is eight, seven of which the report never mentioned. Two guards --
    the identifier may not be far longer than the word it replaces, and it may
    not live only in tests, because a planted defect never does.
    """
    if len(ident) > 3 * len(word) + 6:
        return False
    #: `post` is a list of (file index, line index) pairs, not file indices.
    post = web.post.get(ident) or ()
    if post and all(web.is_test(fi) for fi, _li in post):
        return False
    return True


def candidates(web, word, stem, k=3):
    """What this report word could be, in this project. Ordered by confidence:
    the word itself if the repo speaks it, then identifiers built from it, then
    synonyms the repo speaks."""
    out = []
    if word in web.vocab:
        out.append(word)
    for key in (word, stem(word)):
        #: shortest first -- the closest thing to the word the user typed
        for ident in sorted(web.whole.get(key, ()) or (), key=lambda x: (len(x), x)):
            if ident not in out and _usable(web, word, ident):
                out.append(ident)
    try:
        for b in sorted(web.bridge(word, 6), key=lambda x: -web.bridge(word, 6)[x]):
            if b not in out:
                out.append(b)
    except Exception:                                          # noqa: BLE001
        pass
    return out[:k]


def queries(web, words, stem, n=4, k=3, keep_original=True):
    """-> up to `n` term-lists, each a complete reading of the report.

    BEST-FIRST, NOT CARTESIAN. The product of 3 choices over 8 words is 6,561
    queries; almost all differ in one unimportant word. Query 1 takes every
    word's first choice. Each later query varies ONE word -- the one with the
    most alternatives, which is where the real ambiguity is -- so `n` queries
    cover `n` genuinely different readings instead of `n` near-duplicates.
    """
    per = OrderedDict()
    for w in words:
        if len(w) < 3:
            continue
        c = candidates(web, w, stem, k=k)
        if c:
            per[w] = c
    if not per:
        return [list(words)]
    base = [c[0] for c in per.values()]
    out = [list(words)] if keep_original else []
    out.append(base)
    order = sorted(per, key=lambda w: -len(per[w]))
    for w in order:
        if len(out) >= n:
            break
        for alt in per[w][1:]:
            if len(out) >= n:
                break
            q = []
            for w2, c in per.items():
                q.append(alt if w2 == w else c[0])
            if q not in out:
                out.append(q)
    return out[:n]
