"""Query terms for the rankers -- the one piece of the old English pipeline
that the token web still needs.

WHY IT IS ITS OWN MODULE NOW. `c2e_web` imported all 157 KB of
`code2english` -- the AST-to-English renderer, its file and function gates,
its embedding hooks -- to reach two functions. The renderer measured
worthless (lexical 0% and structural 0% at rank 1 once the answer leak was
removed) and nothing on the bug-finding path calls it, but the import kept
it, and everything it drags in, alive in every process.

Nothing here renders anything. `split_identifier` is a word splitter and
`_query_terms` is the filter that keeps the QUERY honest -- see its own
docstring for the shelly case that made it necessary.
"""
import re
from functools import lru_cache

_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_SPLIT_SEP = re.compile(r"[_\-.]+")


@lru_cache(maxsize=1 << 18)
def split_identifier(name: str) -> str:
    """`formatBalance_v2` -> "format balance v2". Retrieval-friendly words.

    Memoised: identifiers repeat enormously both within a file and across a
    repo (`self`, `config`, `async_write_ha_state`), and this is called once per
    word occurrence on every file in the gate. The cache turns the repo-wide
    cost from "every occurrence" into "every distinct identifier".
    """
    parts = []
    for chunk in _SPLIT_SEP.split(name or ""):
        if not chunk:
            continue
        parts.extend(p for p in _CAMEL.split(chunk) if p)
    return " ".join(p.lower() for p in parts) or (name or "")


_STOP = {
    "the", "a", "an", "is", "are", "was", "were", "it", "its", "i", "my", "me",
    "and", "or", "but", "of", "to", "in", "on", "at", "for", "with", "from",
    "this", "that", "these", "those", "when", "then", "than", "as", "by", "be",
    "been", "do", "does", "doesn", "don", "not", "no", "so", "if", "else",
    "instead", "like", "acts", "act", "anything", "something", "get", "set",
    "shows", "show", "seems", "always", "never", "one", "some", "any", "all",
    "should", "would", "could", "will", "have", "has", "had", "you", "your",
    "there", "here", "what", "which", "how", "why", "very", "just", "only",
}


_SCAFFOLD = {
    "function", "taking", "call", "return", "returns", "self", "async",
    "await", "value", "text", "purpose", "class", "arguments", "argument",
    "nothing", "index", "item", "items", "data", "result", "true", "false",
    "none", "set", "get", "the", "with", "dot", "and", "otherwise", "then",
}


_JUDGEMENT = {
    "wrong", "right", "correct", "incorrect", "broken", "broke", "breaks",
    "stuck", "backwards", "backward", "reversed", "weird", "odd", "strange",
    "bad", "wrongly", "instead", "supposed", "expected", "expecting",
    "actually", "apparently", "randomly", "sometimes", "suddenly", "still",
    "anymore", "properly", "correctly", "immediately", "unexpected",
    "unexpectedly", "definitely", "obviously", "basically", "literally",
    "looks", "looked", "seems", "seemed", "appears", "appeared", "showing",
    "shows", "shown", "reports", "reporting", "behaves", "behaving",
    "happens", "happening", "fails", "failing", "failed", "stopped",
    "working", "works", "worked",
}


def _query_terms(query: str) -> set:
    """Query terms for the RANKERS, filtered the same way the gate filters.

    The file gate drops `is`, `on`, `the`, `value` -- English stopwords and the
    renderer's own scaffolding -- and the rankers dropped nothing. So the same
    word was noise at stage one and signal at stage three, and the consequence
    was measurable: on the shelly case `RpcBinarySensor.is_on` beat the real bug
    25.1 to 13.6, and 23.0 of its 25.1 came from `is`, `on` and `value`. The
    symptom said "it's showing ... on my shelly"; the ranker read that as a
    query for the identifier `is_on`, which exists on every entity in the repo.

    A user's boilerplate is not inert in a codebase -- `value`, `state`, `set`,
    `on`, `is` are all real identifiers. Filtering the QUERY only: the index
    still holds every token, so a genuinely rare use still matches.
    """
    raw = set(split_identifier(query).split()) | {
        w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9\-]+", query)}
    return {t for t in raw
            if len(t) > 2 and t not in _STOP and t not in _SCAFFOLD
            and t not in _JUDGEMENT}


#: The public spelling. `_query_terms` keeps its underscore because every
#: existing caller writes it that way.
query_terms = _query_terms


# --------------------------------------------------------------------------- #
# File selection, without the renderer
# --------------------------------------------------------------------------- #
#: `walk_python` LIVED IN `code2english` AND COLLECTED ONLY `.py`.
#:
#: Every caller that wanted "the files of this repo" imported the whole
#: renderer to get it, and got a single-language answer: a C++ bug in a repo
#: the indexer fully parses never entered the corpus at all. `filesel` reads
#: its extension set off the polyglot indexer and drops debris, so it is both
#: the right answer and the one `web_locator` and `emit.py` already use.
#:
#: It lives in `pkgs/thinking`, which is not always on `sys.path` for a module
#: in `engine/`, so finding it is done here once rather than in six callers.
_FILESEL = None


def _filesel():
    global _FILESEL
    if _FILESEL is not None:
        return _FILESEL
    import sys
    try:
        import filesel as _f
    except ImportError:
        try:
            from thinking import filesel as _f          # noqa: F401
        except ImportError:
            #: WALK UP AND LOOK FOR IT, rather than trusting a marker file.
            #: `repo_root` wants a `pyproject.toml` or `.git`; a checkout
            #: without either still has `pkgs/thinking/filesel.py`, and the
            #: thing we actually need is that directory, so look for THAT.
            import os
            d = os.path.dirname(os.path.abspath(__file__))
            while True:
                cand = os.path.join(d, "pkgs", "thinking")
                if os.path.isfile(os.path.join(cand, "filesel.py")):
                    for q in (os.path.dirname(cand), cand):
                        if q not in sys.path:
                            sys.path.insert(0, q)
                    break
                nd = os.path.dirname(d)
                if nd == d:
                    raise ImportError(
                        "filesel not found: no pkgs/thinking/filesel.py above "
                        + os.path.dirname(os.path.abspath(__file__)))
                d = nd
            import filesel as _f
    _FILESEL = _f
    return _f


def source_files(root, skip_tests=True, verbose=False):
    """Every source file under `root`, in every language the indexer parses."""
    return _filesel().walk_source(root, skip_tests=skip_tests, verbose=verbose)


def skip_dirs():
    """Directory names never worth walking into."""
    return tuple(_filesel().DEFAULT_IGNORE_DIRS)
