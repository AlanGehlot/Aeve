"""Query expansion, in one place.

WHY THIS FILE EXISTS. The real implementation used to live in `rig.py` and was
installed over `web_locator._expand_terms` by assignment at import time. The
stub it replaced returns its input unchanged, so any caller that imported
`web_locator` WITHOUT importing `rig` silently got no expansion at all and
nothing said so. That is the same failure as the stale `c2e_web.py` that
shadowed the patched module: behaviour decided by import order.

So expansion is a module. `web_locator` imports it; `rig` configures it.

THE TWO CHANNELS

    whole[word]  -> IDENTIFIERS built from the word. Evidence about THIS repo:
                    `error` -> `categorize_error`, `raw_error_message`.
    bridge(word) -> a bare English WORD the corpus happens to speak. Evidence
                    about ENGLISH: `string` -> `thread`, `draw`, `sequence`.

The second is filtered against the corpus vocabulary, so it never invents a
word -- but a bare word is a dead end, because what ranks is a NAME. Measured
on 20 planted bugs, adding bare words made 11 cases worse and 5 better and was
worse than no expansion at all (sum of target ranks 513 against 495).

`syn` picks what happens to a synonym:

    0  discarded                      sum 326   <- default
    1  added as the word itself       sum 513
    2  spent in the dictionary,       sum 333
       `whole[synonym]` -> identifiers, the word never added

Mode 2 is the linkage the web is named for and it repairs mode 1 completely,
but against mode 0 it is 6 better, 6 worse, 8 tied -- noise at n=20. It is kept
because the case it should win is one this corpus cannot pose: a report sharing
no morphology with the code (`bot` -> `ai`, `hangs forever` -> `eof`).

CAPPED AND ORDERED. Identifiers first, synonyms second, because an identifier
is evidence about this repo and a synonym is evidence about English.
"""

CONFIG = {"real": 0, "syn": 0, "k": 6}


def _keys(w, stem):
    """The word and its stem, in a FIXED order.

    This was `{w, STEM(w)}`. A two-element set iterates in hash order, and
    string hashing is randomised per process, so the order identifiers were
    appended in -- and therefore how equal-scoring candidates tie-broke --
    changed between runs of identical code. Measured: two runs of the same
    configuration agreed on 19 of 20 target ranks and produced different
    400-candidate orders. Small, but it means a 1-rank difference between two
    configurations is not evidence of anything.
    """
    return (w,) if stem(w) == w else (w, stem(w))


def configure(**kw):
    """Set by whoever owns the knobs. Unknown keys are ignored, not guessed."""
    for k in ("real", "syn", "k"):
        if k in kw and kw[k] is not None:
            CONFIG[k] = int(kw[k])
    return dict(CONFIG)


def passthrough(words, web, extra=None, cap: int = 32):
    """What shipped: the subset of the user's own words the repo already
    speaks, returned as `added` and never joined to `words`. Kept as the
    `real=0` behaviour so turning expansion off is exactly the old path."""
    seed = list(dict.fromkeys(list(words) +
                              [str(x).lower() for x in (extra or []) if x]))
    try:
        vocab = set(web.vocab)
        more = {x for x in seed if x in vocab and len(x) >= 3}
        return seed, list(more)[:cap]
    except Exception:                                          # noqa: BLE001
        return seed, None


def expand_terms(words, web, extra=None, cap: int = 32, stem=None):
    if not CONFIG.get("real"):
        return passthrough(words, web, extra=extra, cap=cap)
    if stem is None:
        from web_locator import _stemmer
        stem = _stemmer()
    seed = list(dict.fromkeys(list(words) +
                              [str(x).lower() for x in (extra or []) if x]))
    syn_mode, k = int(CONFIG.get("syn") or 0), int(CONFIG.get("k") or 6)
    idents, syns = [], []
    for w in seed:
        if len(w) < 3:
            continue
        for key in _keys(w, stem):
            for ident in sorted(web.whole.get(key, ()) or ()):
                if ident not in seed:
                    idents.append(ident)
        if not syn_mode:
            continue
        try:
            for b in web.bridge(w, k):
                if syn_mode == 1:
                    if b not in seed:
                        syns.append(b)
                    continue
                for key in _keys(b, stem):
                    for ident in sorted(web.whole.get(key, ()) or ()):
                        if ident not in seed:
                            syns.append(ident)
        except Exception:                                      # noqa: BLE001
            pass
    added = list(dict.fromkeys(idents + syns))[:cap]
    return list(dict.fromkeys(seed + added)), added
