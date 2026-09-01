"""c2e_scm — the language's own vocabulary, read from tree-sitter queries.

WHY THIS FILE EXISTS

`c2e_web` carried hand-written sets: `KEYWORD`, `PUNCT`, `SWAPPABLE`,
`SWAP_FAMILY`, `OMITTABLE`, `STRUCTURE`, `_NOINFO`. Every one of them is a fact
about PYTHON, so every one of them is a wall against a second language. Add Go
and `func`/`nil`/`:=` are unknown; add Rust and `fn`/`None`/`match` are
unknown; and the token web silently treats them as identifiers.

nvim-treesitter already ships this knowledge for ~290 languages, written by the
people who maintain each grammar. `highlights.scm` groups the literal tokens of
a language by role:

    [ "and" "in" "is" "not" "or" "del" ] @keyword.operator
    [ "def" "lambda" ]                  @keyword.function
    [ "(" ")" "[" "]" "{" "}" ]         @punctuation.bracket
    [ "+" "-" "<" "<=" ... ]            @operator
    [ (true) (false) ]                  @boolean

So the sets are not written here, they are READ. Nothing in this file names a
Python token.

NO TREE-SITTER RUNTIME IS NEEDED FOR THIS PART. The queries are text, and the
token vocabulary of a language sits in them as plain literals. Running the
queries (which `locals.scm` needs, to tell a PARAMETER from a FIELD) does need
a grammar loaded, and that is a separate step.

A capture whose literals the corpus never contains is dropped at build time, so
a `highlights.scm` that lists a token this repo does not use costs nothing.
"""
import os
import re

#: `"x"` a literal token, `(node)` a grammar node name, `@cap` a capture.
_TOKEN = re.compile(r'"((?:[^"\\]|\\.)*)"|\(([A-Za-z_][A-Za-z0-9_]*)\)|(@[\w.]+)|([\[\]])')


def parse_highlights(text):
    """{capture: (literals, node_names)} from one highlights.scm.

    Handles both shapes the files use: a bracketed group followed by its
    capture, and a single item followed by its capture.
    """
    lits, nodes = {}, {}
    group_l, group_n = [], []
    pend_l, pend_n = None, None
    depth = 0
    for m in _TOKEN.finditer(_strip_comments(text)):
        lit, node, cap, br = m.groups()
        if br == "[":
            depth += 1
            group_l, group_n = [], []
        elif br == "]":
            depth = max(0, depth - 1)
            pend_l, pend_n = list(group_l), list(group_n)
            group_l, group_n = [], []
        elif lit is not None:
            if depth:
                group_l.append(lit)
            else:
                pend_l, pend_n = [lit], []
        elif node is not None:
            if depth:
                group_n.append(node)
            else:
                pend_l, pend_n = [], [node]
        elif cap is not None:
            key = cap[1:]
            if pend_l:
                lits.setdefault(key, set()).update(pend_l)
            if pend_n:
                nodes.setdefault(key, set()).update(pend_n)
            pend_l, pend_n = None, None
    return lits, nodes


def _strip_comments(text):
    return "\n".join(ln.split(";")[0] if not ln.lstrip().startswith('"') else ln
                     for ln in text.splitlines())


def _under(d, *prefixes):
    out = set()
    for k, v in d.items():
        if any(k == p or k.startswith(p + ".") for p in prefixes):
            out |= v
    return out


class Lang:
    """One language's token vocabulary, read from its queries."""

    def __init__(self, name, keywords, operators, punct, words, params_q):
        self.name = name
        self.keywords = keywords
        self.operators = operators
        self.punct = punct
        #: literal words that are VALUES rather than syntax -- booleans, the
        #: null constant. They read as identifiers to a tokeniser and behave
        #: like keywords to a bug: `true`/`false` swap, `none` appears and
        #: disappears. Taken from @boolean and @constant.builtin.
        self.words = words
        #: does this language's locals.scm distinguish a parameter? If it
        #: does, a name bound only as a parameter is not a member of anything
        #: -- which is what makes `self` a member of 3,844 containers today.
        self.has_param_query = params_q

    def __repr__(self):
        return (f"<Lang {self.name} kw={len(self.keywords)} "
                f"op={len(self.operators)} punct={len(self.punct)} "
                f"words={len(self.words)} params={self.has_param_query}>")


def find_queries_dir(start=None):
    """Locate a tree-sitter queries/ directory near the project."""
    here = os.path.dirname(os.path.abspath(start or __file__))
    for base in (here, os.path.dirname(here)):
        for name in os.listdir(base) if os.path.isdir(base) else []:
            if "treesitter" in name.lower().replace("-", ""):
                q = os.path.join(base, name, "queries")
                if os.path.isdir(q):
                    return q
        q = os.path.join(base, "queries")
        if os.path.isdir(q):
            return q
    return None


def load(lang, queries_dir=None):
    """Read one language's vocabulary. Returns None if its queries are absent."""
    qd = queries_dir or find_queries_dir()
    if not qd:
        return None
    d = os.path.join(qd, lang)
    hl = os.path.join(d, "highlights.scm")
    if not os.path.isfile(hl):
        return None
    try:
        text = open(hl, encoding="utf-8", errors="replace").read()
    except Exception:                                         # noqa: BLE001
        return None
    lits, nodes = parse_highlights(text)
    keywords = _under(lits, "keyword")
    operators = _under(lits, "operator", "keyword.operator")
    punct = _under(lits, "punctuation")
    # A boolean or null constant may be written as a literal in one grammar
    # and as a node name in another; take both and let the corpus decide.
    words = (_under(lits, "boolean", "constant.builtin")
             | _under(nodes, "boolean", "constant.builtin"))
    words = {w.lower() for w in words if w.isalpha()}
    params = False
    lo = os.path.join(d, "locals.scm")
    ltext = ""
    if os.path.isfile(lo):
        try:
            ltext = open(lo, encoding="utf-8", errors="replace").read()
        except Exception:                                     # noqa: BLE001
            ltext = ""
    params = "@local.definition.parameter" in ltext
    # A GRAMMAR META-NODE IS NOT A WORD.
    #
    # `((identifier) @constant.builtin (#lua-match? ...))` is a RULE about
    # identifiers, not a literal named "identifier" -- and taking it at face
    # value put `identifier` in the language's word list. `locals.scm` says
    # which node carries names: whatever it captures as @local.reference or
    # @local.definition.* is the identifier node, so exclude those. Derived
    # from the queries, not from a list of node names to ignore.
    meta = set()
    for m in re.finditer(r"\(([A-Za-z_][A-Za-z0-9_]*)\)\s*@local\.(?:reference|definition)",
                         ltext):
        meta.add(m.group(1).lower())
    words -= meta
    return Lang(lang, keywords, operators, punct, words, params)


if __name__ == "__main__":
    import sys
    qd = find_queries_dir(sys.argv[1] if len(sys.argv) > 1 else None)
    print("queries dir:", qd)
    for lang in ("python", "go", "rust", "javascript", "java", "c", "ruby"):
        print(" ", load(lang, qd))
