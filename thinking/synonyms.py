"""
Stage-1 synonym expansion: concept -> code-identifier fragments, from two
complementary offline sources, optionally filtered by the repo's own vocabulary.

  * the programming thesaurus (`thinking/thesaurus.py`) — code jargon WordNet lacks:
    config->conf/settings/env, auth->login/token/session, request->http/get/post.
  * WordNet (`nltk.corpus.wordnet`, GUARDED) — broad English as a semantic graph:
    synonyms plus one level of hyponyms/hypernyms (kill->terminate, number->integer).
    Absent nltk, this contributes nothing and the thesaurus is the whole answer.

WordNet has no "this is the computing sense" tag, so its synsets also carry
murder/slay for "kill". We don't attempt word-sense disambiguation. Instead: we are
expanding only to SEARCH CODE, so any candidate that is not an identifier in this repo
is noise. Pass `repo_vocab` and the codebase itself becomes the sense filter —
`assassinate` drops because it is nowhere in the code; `terminate` survives.
"""
from __future__ import annotations

from typing import Iterable, Optional, Set


def _wordnet_expand(word: str, cap: int = 60) -> Set[str]:
    """WordNet lemmas + one level of hyponyms/hypernyms, as lowercase word fragments.
    Guarded: any failure (no nltk, no corpus) returns an empty set."""
    try:
        from nltk.corpus import wordnet as wn          # optional dependency
    except Exception:
        return set()
    out: Set[str] = set()

    def _grab(synsets) -> None:
        for s in synsets:
            for lm in s.lemmas():
                for part in lm.name().replace("_", " ").lower().split():
                    if len(part) >= 3:
                        out.add(part)

    try:
        syns = wn.synsets(word)
        _grab(syns)
        for s in syns:
            _grab(s.hyponyms())     # children: number -> integer, float
            _grab(s.hypernyms())    # parents
    except Exception:
        return set()
    return set(sorted(out)[:cap])


def expand(terms: Iterable[str], repo_vocab: Optional[Set[str]] = None,
           max_terms: int = 32) -> Set[str]:
    """Concept synonyms for `terms` as code-identifier fragments, excluding the input
    terms. With `repo_vocab`, keep only fragments that actually occur as identifiers in
    the repo (the sense filter). Without it, the caller filters downstream (e.g. the
    file prefilter's own substring match drops fragments present in no file)."""
    from thinking import thesaurus
    norm = [str(t).lower().strip() for t in terms if str(t).strip()]
    seed = set(norm)
    out: Set[str] = set()
    for t in norm:
        try:
            out.update(x.lower() for x in thesaurus.expand(t))
        except Exception:
            pass
        out.update(_wordnet_expand(t))
    out = {o for o in out if len(o) >= 3 and o not in seed}
    if repo_vocab is not None:
        out = {o for o in out if o in repo_vocab}
    if len(out) > max_terms:
        out = set(sorted(out)[:max_terms])
    return out
