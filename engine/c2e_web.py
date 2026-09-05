"""
c2e_web — the token web, built from SOURCE TOKENS, and the tests that judge it.

WHAT IT INGESTS
    The files themselves, broken into tokens. `verbose=False` is THREE nodes:
    `verbose`, `=`, `False`.

    An earlier version of this file built the web on `code2english.build_index`
    -- the ENGLISH RENDERING of the code. That was wrong twice over. It
    inherited the renderer, which is the part of the old design that measured
    worthless (lexical 0% and structural 0% at rank 1 once the answer leak was
    removed). And it discarded the arithmetic symbols, which were in this
    design from its first sentence: "every single word, arithmetic symbol etc
    in file". Rendering also cost ~2 minutes per run; tokenising costs seconds.

FOUR KINDS OF NODE
    identifier   `verbose`, `async_setup_entry`         what the code says
    word         `setup`, `entry`  (pieces of the above) what can reach English
    operator     `=`, `+`, `-`, `>=`                     what a bug actually is
    literal      `#num`, `#str`  (normalised)            presence, not value

    The pieces are the SEAM. `async_setup_entry` will never be a WordNet word;
    `setup` and `entry` are. That is the only route from a user's sentence into
    this vocabulary.

THREE KINDS OF EDGE
    adj      token followed by token, in the real stream. `verbose` `=` `False`
             is a bigram only because the operator survived tokenisation. This
             is what lets the web GENERATE a line instead of a word cloud.
    cooc     tokens in the same window, PMI-weighted. Answers "what else is
             this about" -- expansion, not generation. A set, not a sequence.
    part     identifier <-> its word pieces, both directions.

TWO VOCABULARY RULES
    * DO NOT EXPAND a word the corpus already speaks. Expanding it is how
      "it's showing on" became a query for `is_on`, which beat the real bug
      25.1 to 13.6.
    * DO KEEP only expansions the corpus DOES speak. WordNet says `state` means
      nation, country, department-of-state; none is an identifier, so most
      wrong senses die with no disambiguation model.

    python c2e_web.py <root> --cases cases.json --style vague --generate
"""
from __future__ import annotations

import argparse
import ast as _ast
import json
import hashlib
import keyword
import math
import os
import pickle
import random
import re
import sys
import time
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
#: `code2english` -- the English renderer -- USED TO BE IMPORTED HERE for two
#: functions out of 157 KB. See this file's header: the web is built from
#: source tokens precisely because the rendering measured worthless. The two
#: survivors now live in `c2e_terms`, so nothing on the bug-finding path
#: loads the renderer any more.
import c2e_terms  # noqa: E402
import c2e_scm  # noqa: E402

SCHEMA = 14  # + per-language lexer/alphabet; declared_in via tree-sitter
#: was 11  # + SPiece / NumTok tags, numctx, `;` as punct, end-of-line contexts
#: BUMP THIS WHENEVER A TABLE IS ADDED, not only when the tokeniser changes.
#: `swapctx` and `omitctx` were added without bumping it, so a cache written
#: before they existed loaded cleanly, both tables came back EMPTY, and every
#: `oddity` in the ha_core run was 0.0 -- the one signal that had ever caught a
#: bug was silently switched off for the whole run.

#: Regex rather than the `tokenize` module: tokenize raises on any file that
#: does not parse, and a real corpus always has some. This never fails, and it
#: is roughly 20x faster, which matters at 18,000 files.
#:
#: `num` USED TO BE `\d+\.?\d*`, WHICH DOES NOT KNOW WHAT A NUMBER LOOKS LIKE.
#:
#: It stopped at the first `_`, `e` or `x` -- and since the remainder of a
#: PEP 515 literal begins with an underscore, the `name` branch then matched
#: it and a FAKE IDENTIFIER entered the vocabulary:
#:
#:     1.000_00716_44416_84324e-05 -> num '1.000'  name '_00716_44416_84324e'
#:     1_000_000                   -> num '1'      name '_000_000'
#:     0x1f_ab                     -> num '0'      name 'x1f_ab'
#:     3.14e-5                     -> num '3.14'   name 'e'   num '5'
#:
#: Each one is unique to the single line that wrote it, so under the
#: rarest-first ordering in `c2e_llm.pool_names` they sorted to the FRONT of
#: the shortlist: the first 45 names of one 2,000-name prompt were these, ~600
#: tokens of noise read before anything real. The stray `e` is worse than
#: noise -- it collides with a genuine identifier.
#:
#: The literal is now consumed whole, so it becomes one `#num` and nothing
#: leaks into the names.
#: ONE ALPHABET PER LANGUAGE, NOT ONE PER PROCESS.
#:
#: `_TOK` was a hand-written C-family regex and `KEYWORD`/`PUNCT`/`SWAPPABLE`
#: were module globals read from ONE `highlights.scm` at import. Measured on a
#: TypeScript corpus with the Python alphabet loaded:
#:
#:     =>   ->  '=' '>'      an arrow function read as assignment + comparison
#:     ===  ->  '==' '='     strict equality read as equality + assignment
#:     ??   ->  (dropped)    '?' matched no group at all
#:     `x`  ->  bare words   template literals were not strings
#:     export, const, let, interface -> `ident` at weight 1.0, not `keyword`
#:                                      at 0.25 -- inverted, not merely missing
#:
#: So the lexer is built FROM the grammar too. typescript's highlights.scm
#: yields 54 operators (`===`, `!==`, `=>`, `??`, `??=`, `>>>=`, `&&=`) and 24
#: punctuation marks (`?`, `?.`, `${`) -- none of which any hand-written list
#: here contained.
#:
#: OPERATORS AND PUNCTUATION LEX AS ONE GROUP, LENGTH-SORTED. They overlap
#: between languages -- C++ calls `,` an operator, Rust calls `->` and `=>`
#: punctuation -- so two groups would race. One alternation, longest first, so
#: `===` wins over `==` over `=`. They are still CLASSIFIED apart, by
#: `tok_class`, which asks `t in PUNCT`.
_FALLBACK_OPS = (r"\*\*=|//=|>>=|<<=|\*\*|//|<<|>>|<=|>=|==|!=|\+=|-=|\*=|/=|->|:="
                 r"|[-+*/%<>=!&|^~]|[()\[\]{}:,.;]")
_NUM = (r"0[xXoObB][0-9a-fA-F_]+"
        r"|\d[\d_]*\.?[\d_]*(?:[eE][-+]?\d[\d_]*)?[jJ]?")
#: Single-line for quotes, multi-line for backticks -- a template literal
#: legitimately spans lines and a mis-anchored `.*?` would swallow to the next
#: quote of ANY kind.
#:
#: AND THE BACKTICK IS PER-LANGUAGE. Adding it unconditionally changed 970 of
#: 32,686 Python lines: backtick-quoted prose in a docstring (`render_block`,
#: `conversation_id`) became `#str` and its identifier was lost. Python has no
#: backtick string. Whether a grammar does is asked of the grammar -- a node
#: kind whose name says `template`, matched on the grammar author's own word,
#: the same way `tsgraph` derives function and class kinds.
_STR_BASE = r'"[^"\n]*"|\'[^\'\n]*\''
_STR_TEMPLATE = _STR_BASE + r'|`[^`]*`'
_HAS_TMPL = {}


def _templates(lang):
    if lang in _HAS_TMPL:
        return _HAS_TMPL[lang]
    ok = False
    try:
        import tree_sitter_language_pack as tslp
        L = tslp.get_language(lang)
        ok = any("template" in (L.node_kind_for_id(i) or "")
                 for i in range(L.node_kind_count))
    except Exception:                                          # noqa: BLE001
        ok = False
    _HAS_TMPL[lang] = ok
    return ok


def _tok_re(ops_punct, templates=False):
    body = "|".join(re.escape(o) for o in
                    sorted(ops_punct, key=len, reverse=True)) or _FALLBACK_OPS
    return re.compile(
        r"(?P<name>[A-Za-z_][A-Za-z0-9_]*)"
        r"|(?P<num>" + _NUM + r")"
        r"|(?P<str>" + (_STR_TEMPLATE if templates else _STR_BASE) + r")"
        r"|(?P<op>" + body + r")")


_RULES = {}
_FELL_BACK = {}          # ext -> count, so a corpus that is 40% unrecognised shows


class _Rules:
    __slots__ = ("lang", "KEYWORD", "PUNCT", "SWAPPABLE", "OMITTABLE", "TOK")


def _rules_for(path=None):
    """The alphabet for one file, cached by LANGUAGE (not extension: `.ts`,
    `.mts` and `.cts` are one grammar, `.tsx` is another)."""
    #: NO PATH means a query, and a query gets the default language. An
    #: UNKNOWN EXTENSION is a different thing entirely and must NOT inherit
    #: it: handing a `.md` Python's keyword set is the same bug this whole
    #: change exists to remove, only quieter. It gets the neutral alphabet --
    #: everything is an identifier -- and is counted.
    lang = None
    if path:
        ext = os.path.splitext(str(path))[1].lower()
        try:
            import tsgraph
            lang = tsgraph.EXT2LANG.get(ext)
        except Exception:                                      # noqa: BLE001
            lang = None
        if lang is None:
            _FELL_BACK[ext or "(no extension)"] = \
                _FELL_BACK.get(ext or "(no extension)", 0) + 1
            lang = ""                       # the neutral alphabet, not python
    else:
        lang = os.environ.get("C2E_LANG", "python")
    r = _RULES.get(lang)
    if r is not None:
        return r
    r = _Rules()
    r.lang = lang
    L = c2e_scm.load(lang) if lang else None
    if L is None:
        #: NO GRAMMAR IS NOT A CRASH. Per-file, an unparsed extension has to
        #: degrade to "everything is an identifier", never raise mid-build.
        _FELL_BACK[lang] = _FELL_BACK.get(lang, 0) + 1
        r.KEYWORD, r.PUNCT, r.SWAPPABLE, r.OMITTABLE = set(), set(), set(), set()
        r.TOK = _tok_re(())
    else:
        kw = {k for k in L.keywords if k.isalpha()}
        r.KEYWORD = kw | L.words
        r.PUNCT = set(L.punct)
        r.SWAPPABLE = set(L.operators) | L.words
        r.OMITTABLE = set(kw)
        r.TOK = _tok_re(set(L.operators) | set(L.punct), _templates(lang))
    _RULES[lang] = r
    return r

#: A KEY-SHAPED STRING LITERAL IS A NAME, NOT A WILDCARD.
#:
#: Every literal used to collapse to one `#str`, and `#str` sat in the keyword
#: floor -- so ANY line containing ANY string became a candidate. Measured on
#: one scoped case: 1,449 of 5,057 candidates admitted by `#str` alone, the
#: single largest source of noise in the whole pool. A line is not evidence
#: because it contains a string.
#:
#: Worse, it threw away the only thing that could ever separate a whole family
#: of bugs: `os.environ.get("PYTHONUSERBAS")` and the correct
#: `os.environ.get("PYTHONUSERBASE")` tokenise IDENTICALLY, so `wrong_dict_key`
#: was invisible before scoring even began.
#:
#: So a literal that LOOKS LIKE A NAME -- a dict key, an env var, an option,
#: a path fragment -- also yields its content, lowercased, joining the same
#: vocabulary as identifiers. `"role"` then matches the identifier `role`;
#: `"PYTHONUSERBASE"` becomes a rare token that a one-edit neighbour can be
#: compared against. Prose does not match `_STRKEY`, so a sentence in a
#: message string still contributes nothing but `#str` -- which is the old
#: lesson (a licence header once put `copyright` and `warsaw` into the
#: vocabulary) kept intact.
_STRKEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-]{1,40}$")


#: A STRING IS A STRING AT ANY LENGTH.
#:
#: This pattern used to be `"[^"\n]{0,60}"`. There is no reason a line cannot
#: hold a longer string, and the failure was silent rather than loud: a
#: non-match does not skip the string, it leaves the quotes unconsumed, so
#: `[A-Za-z_]\w*` then ate every word inside. ha_core's error messages entered
#: the vocabulary as identifiers -- "too many requests have been made api,
#: rate limiting is in place" was returned as CODE for a symptom about rows.
#: English prose matching an English symptom is the single most misleading
#: thing this index can do.
#:
#: STRUCTURE IS KEPT, AND WEIGHTED DOWN -- IT IS NOT DELETED.
#:
#: The previous version dropped `if`, `for`, `return`, `not`, `try`, `except`
#: as stopwords and never emitted `(`, `[`, `:`, `,` at all. That is correct
#: for counting shared words and catastrophic for anything that reads a line as
#: a SEQUENCE: `for range len + #num` is then four tokens the index does not
#: contain, and the ordered-match test scored 2/20 for that reason alone.
#: Restoring them took the same test to 13/20.
#:
#: So they come back, in two classes that are not words:
#:
#:   keyword   `if for return not try except while` -- real evidence, but weak.
#:             Every file has them, so they must not outvote an identifier.
#:   punct     `( ) [ ] : ,` -- structure only. Present in the stream so that
#:             order and shape can be read off it, weight ZERO, and never
#:             emitted as a word by the generator: it is applied automatically
#:             where the syntax requires it, not chosen.
#:
#: Arithmetic and comparison operators keep full weight -- `+` vs `-` IS the
#: bug, which is the whole reason operators are in this design.
#: THE LANGUAGE'S OWN VOCABULARY, READ FROM ITS TREE-SITTER QUERIES.
#:
#: `KEYWORD`, `PUNCT`, `SWAPPABLE`, `SWAP_FAMILY`, `OMITTABLE` and `STRUCTURE`
#: were all written out by hand, and every one of them was a fact about PYTHON
#: -- so every one was a wall against a second language. Add Go and `func`,
#: `nil`, `:=` are unknown; add Rust and `fn`, `None`, `match` are unknown; the
#: web would treat them as ordinary identifiers and never notice.
#:
#: nvim-treesitter ships this for ~290 languages, written by the people who
#: maintain each grammar. `c2e_scm` reads the literals straight out of
#: `highlights.scm`, so these sets are no longer typed here, they are LOADED.
#: Switching language is picking a different directory.
LANG = c2e_scm.load(os.environ.get("C2E_LANG", "python"))
if LANG is None:                                              # pragma: no cover
    raise SystemExit(
        "c2e_web: no tree-sitter queries found.\n"
        "  The token classes are read from highlights.scm rather than hard-\n"
        "  coded, so a queries/<lang>/ directory is required. Put one beside\n"
        "  this file (nvim-treesitter's `queries/` will do) or set C2E_LANG.")

#: Multi-word entries ("is not", "not in") are phrases the highlighter groups;
#: the tokeniser sees their parts, so only single words are kept.
#: THE GLOBALS ARE NOW THE CORPUS UNION, NOT ONE LANGUAGE.
#:
#: Classification of a token FROM A FILE is per-file (`_rules_for`). But two
#: things cannot be: the query side -- `scope_of` filters the USER'S words and
#: no file is in scope -- and `Web.STRUCTURE`, which is used as a fixed-width
#: alphabet (`len(out) < 3 + len(self.STRUCTURE)`), so a per-file STRUCTURE
#: would mean per-file vector dimensions and nothing would compare.
#:
#: Both want the same answer: is this token structure in ANY language this
#: corpus contains. `Web.build` unions in each language it meets; the seed is
#: the default so a query still works before any corpus is loaded.
_KW = {k for k in LANG.keywords if k.isalpha()}
KEYWORD = _KW | LANG.words
PUNCT = set(LANG.punct)

#: The tokens a bug of this kind actually swaps. Comparisons, additive and
#: multiplicative operators, the two booleans, and a normalised literal.
#: Deliberately small: the point is to ask "which of these does the corpus put
#: here", and a big set makes every context unique and the statistic empty.
#: Anything the language calls an operator can be swapped for another, and
#: so can a boolean -- `true` for `false` is the same shape of mistake as `<`
#: for `<=`. Which ones are ALTERNATIVES is not written down anywhere: it is
#: asked of the corpus, in `oddity`, from what this repo actually writes
#: between the same two neighbours.
SWAPPABLE = set(LANG.operators) | LANG.words

#: A bug can DELETE a keyword -- a missing `await`, a missing `not`. Any of
#: them, so all of them; `omitctx` is pruned by support afterwards, which is
#: the corpus deciding rather than a list deciding.
OMITTABLE = set(_KW)

GAP = "\u2205"

#: `SWAP_FAMILY` IS GONE. It named the alternatives by hand -- `<` with `<=`,
#: `+` with `-` -- which is another Python fact, and wrong for a language whose
#: operators differ. `oddity` now reads the family off the context: whatever
#: the corpus has written between these two neighbours IS the set of
#: alternatives here, and nothing else is.

#: What a token is worth when something is being SCORED. Structure is real and
#: weak; identifiers and operators are the evidence.
W_IDENT, W_OP, W_LIT, W_KEYWORD, W_PUNCT = 1.0, 1.0, 0.5, 0.25, 0.0
#: SHORT NAMES ARE KEPT, WEIGHTED LIKE KEYWORDS.
#:
#: `len(tok) > 2` deleted `i`, `n`, `x`, `it`, `k` -- the loop variables. As
#: words they say nothing, which is why they were dropped. But
#: `for i in range(len(x) + 1)` IS the off-by-one shape, and without `i` that
#: sequence cannot match anything. Third time the same trade was made wrongly:
#: worthless for counting, load-bearing for order.
W_SHORT = 0.25


#: OPERATORS MATCH BY FAMILY, NOT BY IDENTITY.
#:
#: For a boundary or sign bug THE OPERATOR IS THE THING THAT IS WRONG.
#: `len(steps) < 2` became `<= 2`; a query asking for `<` therefore matches the
#: CORRECT shape and misses the defect. Requiring the exact operator presumes
#: the answer -- the same mistake as requiring `await` to find a missing
#: `await`. Patching `>=` into the query list only fixed the one case that was
#: visible; `<`/`<=`, `+`/`-`, `+=`/`-=` all had the same hole.
#:
#: So a comparison in a query matches ANY comparison, and an additive operator
#: matches any additive operator. Which one is actually there is what the
#: reader decides, and it is precisely what a boundary complaint cannot know.
_FAMILY = {}
for _fam in (("<", "<=", ">", ">=", "==", "!="),
             ("+", "-", "+=", "-="),
             ("*", "/", "//", "%", "*=", "/=")):
    for _o in _fam:
        _FAMILY[_o] = _fam[0]


def same_tok(q: str, t: str) -> bool:
    """Does stream token `t` satisfy query token `q`?"""
    if q == t:
        return True
    return q in _FAMILY and _FAMILY.get(t) == _FAMILY[q]


def tok_class(t: str) -> str:
    if t in PUNCT:
        return "punct"
    if (t[0].isalpha() or t[0] == "_") and len(t) <= 2 and t not in KEYWORD:
        return "short"
    if t in ("#num", "#str"):
        return "lit"
    if t in KEYWORD:
        return "keyword"
    if t[0].isalpha() or t[0] == "_":
        return "ident"
    return "op"


_CLASS_W = {"punct": W_PUNCT, "lit": W_LIT, "keyword": W_KEYWORD,
            "ident": W_IDENT, "op": W_OP, "short": W_SHORT}


#: `_NOINFO` IS GONE. It listed `self, cls, value, data, name, args, result`
#: by hand, which is Python convention and would be wrong the moment a second
#: language arrived.
#:
#: The derived replacement is in `locals.scm`, which every grammar ships:
#: `@local.definition.parameter` versus `@local.definition.var` / `.field` /
#: `.function`. A name bound only ever as a PARAMETER is not a member of
#: anything -- which is exactly why `self` is currently recorded as a member
#: of 3,844 containers and lands on every method body line. Reading it needs
#: the queries to be RUN, not just read, so it waits on a tree-sitter runtime;
#: `Lang.has_param_query` already reports whether the language supports it.
_NOINFO = frozenset()

#: How much a run is rewarded for its matched query tokens living in one
#: container. 0.0 = the behaviour this file had before the term existed.
COHERENCE_W = 0.0

#: How much a token's LINKERS vote on whether it is relevant here. 0.0 = off.
LINK_W = 0.0


def tok_weight(t: str) -> float:
    """0.0 for punctuation: it shapes the line, it never votes on it.

    `#str` NOW WEIGHS THE SAME AS PUNCTUATION, and for the same reason.
    Every literal in the repo collapses to this one token, so THAT a line
    holds a string is shape -- like a bracket -- while WHICH string it holds
    is thrown away by the collapse. It was scoring 0.5, which is how a line
    earned rank for containing any string at all: `#str` admitted 1,449 of
    5,057 candidates in one scoped case and was paid for every one.

    It stays in the token stream and in `Web.STRUCTURE`, so a line whose only
    reachable token is a string is still a CANDIDATE -- deleting it from the
    floor cost three cases on ansible (`put_output.get("Path")`,
    `mount_info.get("attributes")`, and one line that tokenises to `f #str`
    entire). Presence is kept; the free rank is not.

    The string's identity is not lost, either: `_STRKEY` literals also yield
    their content as ordinary tokens, and those are weighted like any other
    name.
    """
    if t == "#str" or t in _NOINFO:
        return 0.0
    return _CLASS_W[tok_class(t)]


def is_word(t: str) -> bool:
    """Can the generator CHOOSE this token? Punctuation is applied, not
    chosen -- it is emitted where the syntax needs it and nowhere else."""
    return t not in PUNCT


_COMMENT = re.compile(r"#[^\n]*")
_DOCSTR = re.compile(r'("""|\'\'\')(?:(?!\1).)*\1', re.S)


#: Where the scanner has to stop. Everything between two of these is copied
#: wholesale, so a file with few strings costs a handful of jumps instead of
#: one Python-level step per character.
_SKIP = re.compile(r"#|\"\"\"|\'\'\'|\"|\'")


def _strip(src: str) -> str:
    """Remove comments and docstrings WITHOUT MOVING ANY LINE.

    Three things this must get right, all learned the hard way:

    * NEWLINES ARE PRESERVED. Substituting a space for a forty-line docstring
      collapses it to one line, so every stored line number after it is wrong
      and the emitted runs are prose from the wrong part of the file.
    * PAIRING MUST BE SCANNED, NOT REGEXED. A regex pairs triple quotes in
      document order, so ONE triple quote inside an ordinary string shifts
      every pair after it and leaves alternate real docstrings exposed.
      Selection then returned English prose presented as code.
    * IT MUST NOT WALK EVERY CHARACTER. The first correct version did, and at
      18,468 files that alone was ~5.8 million `startswith` calls and a third
      of an eleven-minute build. This jumps between interesting positions.
    """
    out, i, n = [], 0, len(src)
    while i < n:
        m = _SKIP.search(src, i)
        if not m:
            out.append(src[i:])
            break
        out.append(src[i:m.start()])          # plain code, copied in one go
        i, tok = m.start(), m.group()
        if tok == "#":
            j = src.find("\n", i)
            i = n if j < 0 else j
        elif len(tok) == 3:                   # docstring: blank it, keep lines
            j = src.find(tok, i + 3)
            j = n if j < 0 else j + 3
            out.append("\n" * src.count("\n", i, j))
            i = j
        else:                                 # ordinary string: keep as-is
            j, q = i + 1, tok
            while j < n and src[j] != q and src[j] != "\n":
                j += 2 if src[j] == "\\" else 1
            j = min(j + 1, n)
            out.append(src[i:j])
            i = j
    return "".join(out)


_NOISE = {"the", "an", "of", "to", "it", "its"}


def declared_in(src: str, path=None):
    """REAL CONTAINMENT, FROM THE PARSE TREE.

    `scope`/`owner` crossed every scope word with every token in the file --
    quadratic, 48 MB on a 343-file corpus, and wrong: it said `snmp` contains
    `logging` because both appear in `snmp/sensor.py`.

    This asks the parser instead. A class contains its methods, its class-level
    attributes and every `self.x` it assigns; a function contains its
    parameters and the names it binds. So `SnmpData` really does contain
    `async_update` and `errindex`, and nothing else pretends to.

    Returns {container_name: {names bound inside it}}. Names are lowercased,
    which is the same normalisation the token stream uses.

    Falls back to {} for a file that does not parse -- a real corpus always has
    some, and the token index never depended on parsing.

    EVERY GRAMMAR, NOT JUST PYTHON. `_ast.parse` is Python's parser, and this
    function is where `contains`/`container` come from -- so on a TypeScript
    corpus it raised on the first file, returned {} for all 1450, and the
    whole containment channel of the ranker was off with nothing to say so.
    `linker` answers the same question from the parse tree of whatever
    language the file is in; the Python parser stays as the fallback for a
    file whose extension has no grammar.
    """
    if path:
        try:
            import linker as _lk
            import tsgraph as _ts
            parser, lang = _ts.parser_for(path)
            if parser is not None:
                raw = src.encode("utf-8", "replace") if isinstance(src, str) \
                    else src
                fk, ck, _d = _ts.kinds_for(lang)
                scopes = {}
                _lk._Walk(path, raw, fk, ck, scopes).walk(
                    parser.parse(raw).root_node)
                out = {}
                for _q, sc in scopes.items():
                    if sc.kind == "module":
                        continue
                    v = {w.lower() for w in (sc.defines | sc.attrs)
                         if len(w) > 1}
                    if v:
                        out.setdefault(sc.name.lower(), set()).update(v)
                return out
        except Exception:                                     # noqa: BLE001
            pass
    try:
        tree = _ast.parse(src)
    except Exception:                                         # noqa: BLE001
        return {}
    out = defaultdict(set)

    def bind(container, name):
        if name and len(name) > 1:
            out[container].add(name.lower())

    def walk(node, container):
        for ch in _ast.iter_child_nodes(node):
            if isinstance(ch, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
                bind(container, ch.name)
                for a in list(ch.args.args) + list(ch.args.kwonlyargs):
                    bind(ch.name.lower(), a.arg)
                walk(ch, ch.name.lower())
            elif isinstance(ch, _ast.ClassDef):
                bind(container, ch.name)
                walk(ch, ch.name.lower())
            else:
                if isinstance(ch, _ast.Name) and isinstance(ch.ctx, _ast.Store):
                    bind(container, ch.id)
                elif isinstance(ch, _ast.Attribute) and isinstance(
                        ch.ctx, _ast.Store):
                    bind(container, ch.attr)
                walk(ch, container)

    walk(tree, "")
    out.pop("", None)
    return out


def split_ident(name: str):
    """`async_setup_entry` -> [async, setup, entry]. The seam lives here.

    HYPHENS AND DOTS SEPARATE WORDS TOO, and only path segments ever carry
    them -- which is exactly where this mattered. `packaging/cli-doc/build.py`
    kept `cli-doc` as one opaque piece, so a complaint naming `cli` did not
    reach it, the scope filled with `lib/ansible/cli/` instead, and the search
    ran over 8,223 lines of the wrong 74 files. The target was never in the
    set, so nothing downstream could have found it.
    """
    parts = (re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
             .replace("_", " ").replace("-", " ").replace(".", " "))
    return [p for p in parts.lower().split()
            if len(p) > 2 and p not in _NOISE and p not in KEYWORD]


#: TWO KINDS OF TOKEN CARRY A TAG. Both are plain `str` for every purpose that
#: matches, hashes, pickles or prints them -- `SPiece("not") == "not"`, and
#: `NumTok("1") == "#num"` -- so nothing that lands, composes or indexes
#: changes. Only `oddity` looks at the tag.
#:
#: SPiece: a WORD PIECE THAT CAME OUT OF A STRING LITERAL.
#:
#: `"NOT": "NOT",` in a keyword table used to put the token `not` into the
#: stream twice, between `#str` and `:` -- a context the corpus never writes
#: `not` in. `oddity` then scored the line as a MISSING-TOKEN anomaly at
#: p=0.00, twice, and a 700-line keyword table summed to 1,185 points of
#: "anomaly" and took rank 1 on a report about a C++ string length. Measured
#: on L2D: oddity was 95% of the winners' score, and most of it was this.
#: Dropping the piece instead costs the match (`'return'` in a grammar table
#: IS what a report about returning is about): three cases lost 10-40 ranks.
#: So the piece stays in the stream for matching and is tagged as prose for
#: the syntax statistics: it never forms a swap/omit context and is never
#: tested as a swappable or omittable token.
#:
#: NumTok: A NUMERIC LITERAL THAT REMEMBERS ITS VALUE.
#:
#: `#num` erases the one thing a constant bug changes. `int str_len = 0;`
#: and `int str_len = 1;` tokenise identically, so `oddity` had nothing to
#: ask. The value rides on the token (`.val`) and `numctx` records which
#: values the corpus writes between the same two neighbours -- `= 0 ;`
#: fifty-eight times, `= 1 ;` eight -- so a rare value in a habitual slot is
#: a surprise like any other. Values are compared as written, lowercased.
#: One warning per process when a file cannot be read. See `func_of`.
_FUNCMAP_FAILED = []

#: One warning per process when the Rust scan declines. See `compose`.
_RUST_DECLINED = []


class SPiece(str):
    """A word piece lifted out of a string literal. See above."""
    __slots__ = ()


class CapKw(str):
    """A keyword-spelled token that was written with a CAPITAL letter in the
    source -- `Exec(`, `Type`, `Match` -- which no keyword ever is. Lowercased
    like every other name so it lands and matches as before, and tagged so
    the syntax statistics never test it as a keyword."""
    __slots__ = ()


class CasedName(str):
    """A name token, lowercased, that REMEMBERS how it was written.

    `split_ident` finds a camelCase seam with `([a-z0-9])([A-Z])` -- and was
    handed a token the tokeniser had already lowercased, so the seam was gone
    before it looked. Python never showed it: `async_setup_entry` splits on
    `_`, which survives `.lower()`. TypeScript, Java, C#, Kotlin and Swift are
    camelCase, and on a 50-file TypeScript corpus `whole` held 165 word ->
    identifier links for a 5,434-token vocabulary -- `useState` never reached
    `state`, `handleTranscription` never reached `transcription`, so the whole
    English->code seam had nothing to land on.
    """
    __slots__ = ("orig",)

    def __new__(cls, low, orig):
        o = str.__new__(cls, low)
        o.orig = orig
        return o

    def __reduce__(self):
        return (CasedName, (str(self), self.orig))


class NumTok(str):
    """`#num`, with the literal it stands for in `.val`."""
    __slots__ = ("val",)

    def __new__(cls, text):
        o = str.__new__(cls, "#num")
        o.val = str(text).lower().replace("_", "")
        return o

    def __reduce__(self):
        return (NumTok, (self.val,))


_KWALL = frozenset(KEYWORD) | frozenset(LANG.words)


#: The identifiers inside a `${ ... }` interpolation.
_INTERP = re.compile(r"\$\{[^}]*?([A-Za-z_][A-Za-z0-9_]*)")


def _ctxtok(t):
    """What a token counts as when it is a NEIGHBOUR in a context key: a
    string piece is the string it came from, not a word in the syntax."""
    return "#str" if isinstance(t, SPiece) else str(t)


def file_tokens(path: str):
    """The token STREAM of one file, in order. Order is the whole point."""
    try:
        src = open(path, encoding="utf-8", errors="replace").read()
    except Exception:                                         # noqa: BLE001
        return
    # STRIP COMMENTS AND DOCSTRINGS. A licence header put `copyright`,
    # `foundation`, `author`, `barry`, `warsaw` into the email module's
    # vocabulary, and the generator duly composed "foundation author : #str".
    # Prose about code is not code, and this web is supposed to be the second.
    src = _strip(src)
    _R = _rules_for(path)
    for m in _R.TOK.finditer(src):
        kind, tok = m.lastgroup, m.group()
        if kind == "name":
            low = tok.lower()
            if low not in _NOISE:
                if low != tok and low in _KWALL:
                    yield CapKw(low)
                elif low != tok:
                    yield CasedName(low, tok)      # camelCase seam preserved
                else:
                    yield low
        elif kind == "op":          # operators AND punctuation, one group now
            yield tok
        elif kind == "num":
            yield NumTok(tok)   # normalised: which number is noise, that there
        elif kind == "str":     # IS a literal is not
            yield "#str"
            inner = tok[1:-1]
            #: A TEMPLATE'S ${...} HOLDS REAL REFERENCES. Swallowing the whole
            #: literal would delete them; leaking them raw (what the old lexer
            #: did, having no backtick rule) put `hi` and `{` in the vocabulary.
            #: Same answer as `_STRKEY`: the literal is `#str` AND its names
            #: are names.
            if tok[0] == "`":
                for pc in _INTERP.findall(inner):
                    if len(pc) > 2 and pc.lower() not in _NOISE:
                        yield SPiece(pc.lower())
            if _STRKEY.match(inner):
                for pc in inner.lower().replace(".", " ").replace("-", " ").split():
                    if len(pc) > 2 and pc not in _NOISE:
                        yield SPiece(pc)


def line_tokens(text: str, path=None):
    """Same tokenisation, for an arbitrary slice of source.

    `path` picks the alphabet. Without one the default language is used --
    correct for a query, and for a caller that has no file it is the only
    thing available."""
    for m in _rules_for(path).TOK.finditer(text):
        kind, tok = m.lastgroup, m.group()
        if kind == "name":
            low = tok.lower()
            if low not in _NOISE:
                if low != tok and low in _KWALL:
                    yield CapKw(low)
                elif low != tok:
                    yield CasedName(low, tok)      # camelCase seam preserved
                else:
                    yield low
        elif kind == "op":          # operators AND punctuation, one group now
            yield tok
        elif kind == "num":
            yield NumTok(tok)
        elif kind == "str":
            yield "#str"
            inner = tok[1:-1]
            #: A TEMPLATE'S ${...} HOLDS REAL REFERENCES. Swallowing the whole
            #: literal would delete them; leaking them raw (what the old lexer
            #: did, having no backtick rule) put `hi` and `{` in the vocabulary.
            #: Same answer as `_STRKEY`: the literal is `#str` AND its names
            #: are names.
            if tok[0] == "`":
                for pc in _INTERP.findall(inner):
                    if len(pc) > 2 and pc.lower() not in _NOISE:
                        yield SPiece(pc.lower())
            if _STRKEY.match(inner):
                for pc in inner.lower().replace(".", " ").replace("-", " ").split():
                    if len(pc) > 2 and pc not in _NOISE:
                        yield SPiece(pc)


#: THE PHRASE->CODE-SHAPE TABLES ARE GONE (`SHAPE`, `INTENT`, `intent_for`,
#: `queries_for`, `shape_for`).
#:
#: They were keyed on `plant_bugs`' own sentences -- "drops the first",
#: "skips the boundary", "out by one in the wrong direction", "reports off",
#: "never shows as enabled" -- and one entry even named an ha_core
#: identifier, `entity_description`. `INTENT` had no callers at all; `SHAPE`
#: was read only by the legacy `--generate` path. Dead or nearly dead, they
#: were still a transcription of the eval sitting in the source, and an audit
#: that finds them and leaves them is not an audit.
#:
#: Nothing replaces them. `derive_bridge` asks the repo which English it puts
#: around each Python token; `Web.STRUCTURE` lists the tokens themselves.

#: THE HAND-WRITTEN ENGLISH LEXICON IS GONE. It was 40 keys, and an audit
#: against the bug generator's own symptom vocabulary said 62% of them were
#: words that generator emits -- I read symptoms in a log and wrote entries
#: for the words in them. That is fitting to one eval, not building a method,
#: and it is the same mistake as the deleted INTENT table and the HyDE leak.
#:
#: What replaces it is `Web.derive_bridge`, which asks the REPO which English
#: it puts around each Python token, and `Web.STRUCTURE`, which lists the
#: tokens themselves -- a fact about Python, not about any eval.
#:
#: Measured on the stand-in corpus, presence of the buggy line:
#:     hand-written lexicon (contaminated) : 20/20
#:     derived from the corpus, zero hand-written english : 16/20
#: The four the honest version loses are `except indexerror :` x3 and one
#: `return false`. That gap is the real cost of the contamination, and 16 is
#: the number that means anything.


def _morph(w):
    """Plain English variants of one word. No dictionary, no dependency."""
    out = {w}
    for suf, rep in (("ies", "y"), ("es", ""), ("s", ""), ("ing", ""),
                     ("ed", ""), ("ly", ""), ("ment", ""), ("tion", "te"),
                     ("ation", "ate"), ("ness", "")):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            out.add(w[:-len(suf)] + rep)
    out.add(w + "s")
    out.add(w + "ed")
    out.add(w + "ing")
    if w.endswith("e"):
        out.add(w[:-1] + "ing")
    return out



_TS_CACHE = {}

def get_ts_query(lang):
    if lang in _TS_CACHE: return _TS_CACHE[lang]
    try:
        import tree_sitter
        import tree_sitter_language_pack as tslp
        parser = tslp.get_parser(lang)
    except Exception:
        _TS_CACHE[lang] = None
        return None
        
    import os
    here = os.path.dirname(os.path.abspath(__file__))
    qdir = None
    for base in (here, os.path.dirname(here)):
        for name in os.listdir(base) if os.path.isdir(base) else []:
            if "treesitter" in name.lower().replace("-", "") and "textobjects" not in name:
                q = os.path.join(base, name, "queries")
                if os.path.isdir(q):
                    qdir = q; break
        if qdir: break
        q = os.path.join(base, "queries")
        if os.path.isdir(q): qdir = q; break
            
    if not qdir: 
        _TS_CACHE[lang] = None
        return None
        
    scm_path = os.path.join(qdir, lang, "locals.scm")
    if not os.path.isfile(scm_path): 
        _TS_CACHE[lang] = None
        return None
        
    try:
        # FOLLOW `; inherits:`. cpp/locals.scm is one inherits line plus the
        # delta C++ adds, so reading the file directly compiles a query missing
        # its parent's patterns -- and for a language whose locals.scm is ONLY
        # an inherits line the query compiles to nothing, no definitions are
        # found, and polyglot_func_map silently returns the Python indentation
        # fallback. c2e_scm already resolves this for highlights.scm.
        try:
            scm_text = c2e_scm._read_with_inherits(qdir, lang, "locals.scm")
        except Exception:                                     # noqa: BLE001
            scm_text = ""
        if not scm_text:
            scm_text = open(scm_path, encoding='utf-8', errors='ignore').read()
        query = tree_sitter.Query(tslp.get_language(lang), scm_text)
        _TS_CACHE[lang] = (parser, query)
        return _TS_CACHE[lang]
    except Exception:
        _TS_CACHE[lang] = None
        return None

def polyglot_func_map(src, path=None):
    """{line index (0-based): innermost def/class name} using tree-sitter.

    THE QUERY FILES ARE NOT A COMPLETE ANSWER, AND FAIL SILENTLY.

    `cpp/locals.scm` captures a method DECLARATION -- `(field_declaration
    (function_declarator (field_identifier)))` -- and has no pattern for a
    `function_definition` with a body inside a `struct`, which is how a great
    deal of C++ is written. Measured: `brainfuck.cpp` 0 of 189 lines attributed,
    `ast_eval.cpp` 0 of 262, `regex.cpp` 0 of 279. The indentation fallback
    then returns nothing too, because those languages are not indented into
    blocks. A file with no attributed lines yields no candidate functions at
    all, so the bug in it is not ranked badly -- it cannot be found.

    So when the query answers with nothing, walk the parse tree directly.
    Node TYPES are the stable part across grammars; the query files are a
    per-language artefact maintained for editor highlighting.
    """
    if not src: return {}
    fallback = func_map(src)
    if not path: return fallback

    def _best(fb, walk):
        #: A DICT OF EMPTY STRINGS IS TRUTHY. `fallback or walk()` therefore
        #: never called the walk: the indentation map returns one entry per
        #: non-blank line, all of them "" for a brace language, and Python
        #: short-circuits on the dict rather than on whether it NAMED anything.
        #: The test has to be "did it attribute a line", not "is it non-empty".
        #: WHICHEVER ATTRIBUTES MORE. "Did it name anything at all" is too
        #: weak: `faang.cpp`'s query answered with a single `default` label
        #: covering 2 lines of 35, which passed that test and hid a walk that
        #: covers the file. Coverage is the honest comparison, and where the
        #: query really is better it wins on the same measure.
        nb = sum(1 for v in fb.values() if v)
        w = walk()
        nw = sum(1 for v in w.values() if v)
        return w if nw > nb else fb

    def _tree_walk():
        try:
            import tsgraph
            return tsgraph.func_map(path, src_text="\n".join(src))
        except Exception:                                       # noqa: BLE001
            return {}
    
    import os
    ext = os.path.splitext(path)[1].lower()
    ext_to_lang = {
        '.py': 'python', '.js': 'javascript', '.jsx': 'javascript',
        '.ts': 'typescript', '.tsx': 'tsx', '.c': 'c', '.h': 'c',
        '.cpp': 'cpp', '.hpp': 'cpp', '.cc': 'cpp', '.cxx': 'cpp',
        '.java': 'java', '.go': 'go', '.rs': 'rust', '.rb': 'ruby', '.php': 'php',
        '.cs': 'c_sharp', '.swift': 'swift', '.kt': 'kotlin'
    }
    lang = ext_to_lang.get(ext)
    if not lang:
        return _best(fallback, _tree_walk)
        
    ts_data = get_ts_query(lang)
    if not ts_data:
        return _best(fallback, _tree_walk)
    parser, query = ts_data
        
    text = "\n".join(src).encode('utf-8')
    try:
        import tree_sitter
        tree = parser.parse(text)
        cursor = tree_sitter.QueryCursor(query)
    except Exception:
        return _best(fallback, _tree_walk)
    
    scopes = []
    defs = []
    
    for pattern_idx, captures in cursor.matches(tree.root_node):
        for cap_name, nodes in captures.items():
            if not isinstance(nodes, list): nodes = [nodes]
            for node in nodes:
                if cap_name == "local.scope":
                    scopes.append(node)
                elif cap_name in ("local.definition.function", "local.definition.method", "local.definition.class"):
                    defs.append(node)
                
    if not defs:
        return _best(fallback, _tree_walk)
        
    def_to_scope = {}
    for d_node in defs:
        best_scope = None
        best_len = float('inf')
        for s_node in scopes:
            if s_node.start_byte <= d_node.start_byte and s_node.end_byte >= d_node.end_byte:
                s_len = s_node.end_byte - s_node.start_byte
                if s_len < best_len:
                    best_len = s_len
                    best_scope = s_node
        if best_scope:
            def_to_scope[d_node] = best_scope
        else:
            def_to_scope[d_node] = d_node.parent if d_node.parent else d_node
            
    m = {}
    sorted_defs = sorted(def_to_scope.keys(), key=lambda x: def_to_scope[x].end_byte - def_to_scope[x].start_byte, reverse=True)
    
    for d_node in sorted_defs:
        s_node = def_to_scope[d_node]
        name = d_node.text.decode('utf-8', errors='ignore')
        start_line = s_node.start_point[0]
        end_line = s_node.end_point[0]
        for i in range(start_line, end_line + 1):
            m[i] = name
            
    #: A QUERY THAT MATCHED BUT NAMED NOTHING IS THE SAME FAILURE AS NO QUERY.
    #: `cpp/locals.scm` finds scopes and definitions, then attributes zero
    #: lines because the definitions it knows about are declarations without
    #: bodies. Check the OUTCOME, not whether the query ran.
    #:
    #: AND FILL, DO NOT REPLACE. Where the query DID name something it is kept
    #: exactly as before -- the Python path is validated and must not move --
    #: but a line it left unattributed belongs to no candidate and can never be
    #: returned by any stage. The tree walk names those: a module-level binding
    #: by what it binds, and the rest `<module>`. Strictly additive.
    walked = None
    if not any(m.values()):
        walked = _tree_walk()
        if any(walked.values()):
            return walked
    if any(not v for v in m.values()) or len(m) < len(src):
        if walked is None:
            walked = _tree_walk()
        for i, name in walked.items():
            if name and not m.get(i):
                m[i] = name

    for i in range(len(src)):
        if i not in m:
            m[i] = ""
            
    return m

def func_map(src):

    """[source lines] -> {line index: innermost def/class name}.

    Built by indentation rather than by parsing. The tokeniser is a regex
    precisely because a real corpus contains files that do not parse, and an
    index that skips those has holes exactly where the messy code is. A wrong
    boundary costs a few lines of context; a missing file costs the case.

    Module level, and taking LINES rather than a file index, because the same
    walk has to answer a second question: which function would a line land in
    if it were inserted here? That is asked of text that is not on disk -- a
    file with a patch's additions spliced in -- and a second copy of this loop
    would be free to drift from the one the corpus is indexed with.

    Blank and comment lines get NO key. A caller resolving a position rather
    than a line must therefore treat a missing key as "no code here", not as
    "module level".
    """
    m, stack = {}, []
    for i, ln in enumerate(src):
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        ind = len(ln) - len(ln.lstrip())
        # ONLY A STATEMENT CAN CLOSE A BLOCK.
        #
        # Popping on any line at a lower indent is wrong, and measurably so:
        # the first version attributed `if key == "switch"` -- plainly inside a
        # function -- to module level, because a closing bracket earlier in the
        # file sat at indent 0 and popped the def. A continuation line's
        # indentation says nothing about scope. So the stack only moves for
        # lines that BEGIN a statement, which is everything a closer, a bare
        # comma or a trailing operator is not.
        if s[0].isalnum() or s[0] in "_@":
            while stack and ind <= stack[-1][0]:
                stack.pop()
            if s.startswith(("def ", "async def ", "class ")):
                nm = s.split("(")[0].split(":")[0].split()[-1]
                stack.append((ind, nm))
            elif (s.endswith(":") and " " not in s and len(s) > 1
                    and s[:-1].isidentifier()
                    and not keyword.iskeyword(s[:-1])):
                # Assembly / C label fallback (e.g. "_start:").
                #
                # THE KEYWORD TEST IS NOT OPTIONAL. Without it `try:`, `else:`
                # and `finally:` all match -- they end in a colon and contain
                # no space -- so every line inside a try block was attributed
                # to a function called `try`. Measured before the guard: the
                # body of `Cache.put` split away from `put` and a phantom
                # candidate `store.py::try` competed with it in the pool, which
                # is retrieval damage in the language everything here is
                # measured on. `.isidentifier()` also drops `x[0]:` and
                # annotations that reach this branch.
                nm = s[:-1]
                stack.append((ind, nm))
        m[i] = stack[-1][1] if stack else ""
    return m


class Web:
    _warned_wordnet = False
    _errs = None
    _derived = None
    _morphemes = None
    _segcache = {}
    _deepcache = {}
    _pathcache = {}

    def __init__(self):
        self.vocab: Counter = Counter()
        self.adj: dict = defaultdict(Counter)     # ordered: a -> b
        self.cooc: dict = defaultdict(Counter)    # unordered, windowed
        self.part: dict = defaultdict(set)        # identifier -> word pieces
        #: Which languages this corpus actually contains -- the union above is
        #: widened once per language, not once per file.
        self.langs: set = set()
        self.whole: dict = defaultdict(set)       # word piece -> identifiers
        self._bridge: dict = {}
        #: file index -> {line: enclosing def name}. Built lazily by `func_of`
        #: and never pickled -- it is derived from the source on disk, so a
        #: cached web that outlived an edit would otherwise carry stale spans.
        self._funcmap: dict = {}
        self.n_win = 0
        # REAL SEQUENCES, not statistics about them.
        #
        # `post` maps a token to the actual places it occurs: (file index,
        # line number). `files` is the file list those indices point into.
        # Generation then EMITS A REAL RUN OF SOURCE rather than inventing one.
        #
        # The first version of this file did the opposite -- a beam search over
        # bigrams -- and produced "email mime nonmultipart mimenonmultipart".
        # Every pair in that chain is real and the chain itself never existed
        # anywhere. Chaining probable pairs is not the same as a probable
        # sequence, and in Python raw-token adjacency is dominated by dotted
        # attribute chains, so a walk mostly reconstructs import paths.
        self.post: dict = defaultdict(list)
        self.files: list = []
        # CONTAINMENT. The edge that was missing.
        #
        # `errindex` is not an arbitrary name floating in a corpus -- it lives
        # inside `SnmpData.async_update` inside `snmp/sensor.py`. A user can
        # never guess `errindex`, but they CAN say "snmp", and everything in
        # that scope should be reachable from its name. That is what a user
        # means by "inventory": a class, and the things belonging to it.
        #
        # Substring links (`row` -> `row_offset`) and a 24-token co-occurrence
        # window cannot express this: a module name and a token deep inside one
        # of its methods are hundreds of tokens apart and never share a window.
        self.scope: dict = defaultdict(set)     # scope word -> tokens inside it
        self.owner: dict = defaultdict(set)     # token -> scope words
        # A scope word is also a PLACE, not only a bag of tokens. `asyncio`
        # names 33 files; the buggy line inside one of them contains the word
        # `asyncio` nowhere, because it is in the path. Keeping the file sets
        # is what lets a stated module name seed and satisfy `must`.
        self.scope_files: dict = defaultdict(set)   # scope word -> {file idx}
        self.fscope: dict = defaultdict(set)        # file idx -> scope words
        # PATH SCOPE ONLY. `scope_files` mixes directory names with every
        # class and def name, so `many` (some `def many`) looked exactly like
        # `habitica` and narrowed the search to one wrong file. A component is
        # a PLACE -- it comes from the path, and nothing else may pretend to.
        self.pscope: dict = defaultdict(set)        # path word -> {file idx}
        # WHAT A CLASS OR FUNCTION REALLY CONTAINS, per the parse tree.
        # `inventory` -> {`array`, `index`, `add_item`, ...}
        self.contains: dict = defaultdict(set)      # container -> its names
        self.container: dict = defaultdict(set)     # name -> its containers
        self._nl: dict = {}                         # file idx -> line count
        # WHAT THIS CODEBASE USUALLY WRITES HERE.
        #
        # A planted bug is a legal line: `len(steps) <= 2`, `return False`,
        # `int(x) + 1`. Nothing in it is wrong on its own, which is why
        # matching a SHAPE finds the correct version just as happily as the
        # buggy one. The symmetry that makes shape-matching useless is exactly
        # what makes this work: one of the two forms is what the repo writes
        # four hundred times, and the other is a hapax.
        #
        # `swapctx[(prev, next)]` counts which swappable token the corpus puts
        # between them. `+` vs `-`, `<` vs `<=`, `true` vs `false`. A line that
        # disagrees with its own codebase in that slot is improbable, and no
        # part of this needs the user's words.
        #: FILES PER TOKEN, UNCAPPED. `post` stops at 40,000 entries, so
        #: `len(post[t])` saturates and `data` reported df=40000 on ha_core --
        #: which made every rarity test on a common word meaningless.
        self.df: Counter = Counter()
        self._segcache: dict = {}
        self._deepcache: dict = {}
        self._pathcache: dict = {}
        self.swapctx: dict = defaultdict(Counter)
        #: (prev, next) -> {omitted token: n, GAP: n}
        self.omitctx: dict = defaultdict(Counter)
        #: (prev, next) -> {numeric literal as written: n}
        self.numctx: dict = defaultdict(Counter)
        #: keywords this corpus demonstrably uses as identifiers (see build)
        self.kw_ident: set = set()
        self._cooc_built = True
        self.corpus_sig = ""
        # LINES, STORED AS SEQUENCES.
        #
        # `adj` is a corpus-wide bigram table: it answers "what follows `=`
        # ANYWHERE", which merges every context in the repo into one blob. A
        # walk over it produced `self = self = self`, because `self` is the
        # commonest successor of `=` and vice versa. That chain occurs in no
        # file. Chaining probable pairs is not a probable sequence.
        #
        # So the unit of storage is the LINE, kept in order, exactly as
        # written. `lines[i]` is a real sequence that really occurs. Nothing
        # downstream invents one -- selection walks stored lines word by word
        # and keeps or abandons them.
        self.lines: list = []        # (file idx, line no, (tok, tok, ...))
        self.lindex: dict = defaultdict(list)   # token -> line ids

    # ---------------------------------------------------------------- build
    def build(self, files, window: int = 24, verbose=True,
              cooc=True, token_scope=True, use_cache=True):
        """One pass. Adjacency, windowed co-occurrence, and the part edges.

        The window is a slice of the token STREAM, not a function: this never
        parses, so it has no notion of a function. 24 tokens is roughly a
        statement or two -- small enough that co-occurrence means something,
        large enough that PMI is not measuring noise.
        """
        t0 = time.time()
        self._cooc_built = bool(cooc)
        self.files = list(files)
        fc = self._fcache_load() if use_cache else {}
        hits = misses = 0
        sigs = []
        for n, f in enumerate(files, 1):
            # Per LINE, so a stored position points at something a human can
            # read back. The token stream alone cannot be shown to anyone.
            fi = n - 1
            # KEYED ON CONTENT, NOT ON mtime.
            #
            # `plant_bugs` writes the same twenty edits from the same seed on
            # every run, so the BYTES repeat even though the timestamps never
            # do. An mtime key therefore missed on every single run -- which is
            # what you saw. A content key hits.
            try:
                raw = open(f, encoding="utf-8", errors="replace").read()
            except Exception:                                 # noqa: BLE001
                continue
            #: THE CORPUS UNION. A token is structure if it is structure in
            #: ANY language this repository contains -- which is the question
            #: `scope_of` asks of a query word, and the alphabet
            #: `Web.STRUCTURE` has to be fixed-width over.
            _r = _rules_for(f)
            if _r.lang not in self.langs:
                self.langs.add(_r.lang)
                KEYWORD.update(_r.KEYWORD); PUNCT.update(_r.PUNCT)
                SWAPPABLE.update(_r.SWAPPABLE); OMITTABLE.update(_r.OMITTABLE)
                Web.STRUCTURE = tuple(sorted(set(Web.STRUCTURE) | _r.KEYWORD
                                             | _r.SWAPPABLE))
            sig = hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:16]
            sigs.append(f"{f}|{sig}")
            got = fc.get(f)
            if got is not None and got[0] == sig and len(got) > 2:
                cached_seqs, cached_decl = got[1], got[2]
                hits += 1
            else:
                cached_seqs = [tuple(line_tokens(t, f))
                               for t in _strip(raw).splitlines()]
                cached_decl = {k: v for k, v in declared_in(raw, f).items()}
                if use_cache:
                    fc[f] = (sig, cached_seqs, cached_decl)
                misses += 1
            seen_here = set()
            for seq in cached_seqs:
                seen_here.update(seq)
            for t in seen_here:
                self.df[t] += 1
            for li, seq in enumerate(cached_seqs):
                if seq:
                    lid = len(self.lines)
                    self.lines.append((fi, li, seq))
                    for t in set(seq):
                        if len(self.lindex[t]) < 40000:
                            self.lindex[t].append(lid)
                for t in set(seq):
                    if len(self.post[t]) < 40000:      # a cap, not a filter
                        self.post[t].append((fi, li))
            # Scope words: the path (module, package) and every class/def name
            # in the file. Both are things a user can plausibly name.
            try:
                rel = os.path.relpath(f).replace(os.sep, "/")
            except ValueError:
                rel = f.replace(os.sep, "/")
            scope_words, path_words = set(), set()
            #: STRIP THE EXTENSION, NOT THREE CHARACTERS.
            #:
            #: `rel[:-3]` is `.py` hardcoded, and it silently truncates every
            #: other language's path words:
            #:     input_handler.h  -> input_handle   (loses the "r")
            #:     WearableImpl.java-> WearableImpl.j
            #:     Button.svelte    -> Button.sve
            #:     tools.cpp        -> tools.
            #: so `pscope`, `scope_files` and `fscope` -- the channel that
            #: answers "which files does this name own" -- were built from
            #: mangled words on every corpus that is not Python. Four of the
            #: pagefind misses were `.svelte` files contributing "sve".
            for seg in os.path.splitext(rel)[0].split("/"):
                path_words |= set(split_ident(seg)) | ({seg.lower()}
                                                       if len(seg) > 2 else set())
            scope_words |= path_words
            for pw in path_words:
                self.pscope[pw].add(fi)
            for seq in cached_seqs:
                if len(seq) > 1 and seq[0] in ("class", "def"):
                    scope_words |= set(split_ident(seq[1])) | {seq[1]}
            for cont, kids in (cached_decl or {}).items():
                self.contains[cont] |= kids
                for k in kids:
                    self.container[k].add(cont)
            stream = [t for seq in cached_seqs for t in seq]
            for sw in scope_words:
                self.scope_files[sw].add(fi)
                self.fscope[fi].add(sw)
            # `scope` / `owner` are every scope word CROSSED WITH every token
            # in its file -- 48 of 64 MB on a 343-file corpus, and quadratic in
            # the same way on ha_core. They exist for containment-as-expansion,
            # which measured worse than not doing it (median rank 5,611 ->
            # 9,842). Selection needs only `pscope`: which files a name owns.
            if token_scope:
                for sw in scope_words:
                    for tok in set(stream):
                        self.scope[sw].add(tok)
                        self.owner[tok].add(sw)
            # `adj` and `part` are built ONLY when something reads them.
            # Selection reads neither: `adj` is for the bigram walk that
            # produced `self = self = self` and measured 0/20, and `part` only
            # ever existed to fill `whole`. Building and pickling them every
            # run was work for nobody.
            seen_split = set()
            for i, tok in enumerate(stream):
                self.vocab[tok] += 1
                if cooc and i + 1 < len(stream):
                    self.adj[tok][stream[i + 1]] += 1
                if tok[0].isalpha() and tok not in seen_split:
                    seen_split.add(tok)
                    for pcs in split_ident(getattr(tok, "orig", tok)):
                        if pcs != tok:
                            self.whole[pcs].add(str(tok))
            # CO-OCCURRENCE IS QUADRATIC IN THE WINDOW AND UNUSED BY --select.
            #
            # 24 tokens is 276 pairs per window, ~5.1 million entries on
            # ha_core, and the selection path never reads one: it walks stored
            # LINES. It exists for `neighbours()` / expansion. Building it
            # anyway cost most of an eleven-minute run for nothing.
            if cooc:
                for s in range(0, len(stream), window):
                    w = sorted(set(stream[s:s + window]))
                    self.n_win += 1
                    for i, a in enumerate(w):
                        for b in w[i + 1:]:
                            self.cooc[a][b] += 1
                            self.cooc[b][a] += 1
            if verbose and n % 2000 == 0:
                print(f"    {n}/{len(files)} files, {len(self.vocab)} tokens, "
                      f"{time.time() - t0:.0f}s", flush=True)
        # Singletons are most of both tables and all of the noise: a pair seen
        # once is a coincidence that would be emitted with full confidence.
        self.corpus_sig = hashlib.sha1(
            "\n".join(sigs).encode()).hexdigest()[:16]
        if use_cache and misses:
            self._fcache_save(fc)
        for tab in (self.adj, self.cooc):
            for a in list(tab):
                keep = {b: c for b, c in tab[a].items() if c > 1}
                if keep:
                    tab[a] = Counter(keep)
                else:
                    del tab[a]
        # A scope word owning most of the corpus names nothing. The checkout
        # directory is the worst offender -- every path starts with it, so it
        # is a scope word matching every file, and it silently made "restrict
        # to the named scope" a no-op in the first measurement of this.
        #: A "KEYWORD" THIS CORPUS USES AS A NAME IS NOT A KEYWORD HERE.
        #:
        #: `OMITTABLE` is read off Python's highlights.scm and contains `type`,
        #: `match`, `exec`, `print`, `case` -- soft keywords and builtins that
        #: are ordinary identifiers in C++ (`int type;`, `Exec(ip, dp)`) and in
        #: plenty of Python (`match.group(1)`). Testing them as omittable
        #: keywords produced 1,087 "inserted keyword" surprises on 8,905 lines,
        #: nearly all of them `node.type` and `Exec(`. The corpus says which
        #: they are: a keyword never follows `.` and is never followed by `,`
        #: `;` `=` or `)`, so a token seen there three times is a name.
        ident_pos = Counter()
        for _fi, _li, seq in self.lines:
            for i, t in enumerate(seq):
                if t in OMITTABLE and not isinstance(t, (SPiece, CapKw)):
                    if (i > 0 and seq[i - 1] == ".") or (
                            i + 1 < len(seq) and seq[i + 1] in (",", ";", "=", ")")):
                        ident_pos[t] += 1
        self.kw_ident = {t for t, n in ident_pos.items() if n >= 3}
        omit_ok = OMITTABLE - self.kw_ident
        #: THE CONTEXT TABLES, built over the whole corpus once every line is
        #: in. THE LAST TOKEN OF A LINE HAS A CONTEXT TOO: `range(1, n-1)`
        #: never looked at it, so `x = 1` -- a literal at the end of the line,
        #: the commonest shape a constant bug has -- was outside every table.
        #: The right neighbour of the last token is the end of the line, `$`.
        #:
        #: THE EXACT NEIGHBOUR PAIR IS TOO SPECIFIC TO FIRE. Measured: of
        #: twenty planted bugs, ELEVEN target lines had no swappable position
        #: with any context at all. So each position is also counted against
        #: its LEFT neighbour alone and its RIGHT neighbour alone, and
        #: `oddity` backs off to those when the pair has no habit.
        for _fi, _li, seq in self.lines:
            for i in range(1, len(seq)):
                t = seq[i]
                if isinstance(t, SPiece):
                    continue          # prose inside a string, not syntax
                l = _ctxtok(seq[i - 1])
                r = _ctxtok(seq[i + 1]) if i + 1 < len(seq) else "$"
                if isinstance(t, CapKw):
                    continue          # `Exec(`: a name spelled like a keyword
                if t in SWAPPABLE:
                    self.swapctx[(l, r)][t] += 1
                    self.swapctx[(l, "*")][t] += 1
                    self.swapctx[("*", r)][t] += 1
                if t in omit_ok:
                    self.omitctx[(l, r)][t] += 1
                    self.omitctx[(l, "*")][t] += 1
                    self.omitctx[("*", r)][t] += 1
                if isinstance(t, NumTok):
                    self.numctx[(l, r)][t.val] += 1
                    self.numctx[(l, "*")][t.val] += 1
                    self.numctx[("*", r)][t.val] += 1
        # A context seen twice is a coincidence. Keep the ones the codebase
        # has actually made a habit of.
        for k in [k for k, c in self.swapctx.items() if sum(c.values()) < 8]:
            del self.swapctx[k]
        # SECOND PASS FOR THE OMISSIONS. Counting "nothing here" for every
        # adjacent pair in the corpus is millions of rows for no reason; only
        # the pairs that SOMETIMES carry an omittable token are interesting, so
        # the gap is counted just for those.
        for _fi, _li, seq in self.lines:
            for i in range(len(seq) - 1):
                #: A PIECE OF A STRING IS NOT A GAP IN THE SYNTAX. The pair
                #: (`#str`, `:`) in `"NOT": "NOT",` is the string itself; its
                #: pieces sit between the two in the stream and must not be
                #: read as "the corpus wrote nothing here".
                if isinstance(seq[i], SPiece) or isinstance(seq[i + 1], SPiece):
                    continue
                l, r = _ctxtok(seq[i]), _ctxtok(seq[i + 1])
                for k in ((l, r), (l, "*"), ("*", r)):
                    if k in self.omitctx:
                        self.omitctx[k][GAP] += 1
        for k in [k for k, c in self.omitctx.items() if sum(c.values()) < 12]:
            del self.omitctx[k]
        for k in [k for k, c in self.numctx.items() if sum(c.values()) < 8]:
            del self.numctx[k]
        n_f = max(1, len(self.files))
        for sw in [s for s, fs in self.scope_files.items()
                   if len(fs) / n_f > 0.2]:
            for fi in self.scope_files.pop(sw):
                self.fscope[fi].discard(sw)
            self.scope.pop(sw, None)
            self.pscope.pop(sw, None)
        for pw in [s for s, fs in self.pscope.items() if len(fs) / n_f > 0.2]:
            self.pscope.pop(pw, None)
        if verbose:
            print(f"  files: {hits} from cache, {misses} re-read")
            print(f"  web: {len(self.vocab)} tokens | "
                  f"{sum(len(v) for v in self.adj.values())} adjacency | "
                  f"{sum(len(v) for v in self.cooc.values())} co-occurrence | "
                  f"{len(self.whole)} word->identifier links | "
                  f"{time.time() - t0:.0f}s")
        return self

    # ------------------------------------------------------------- traverse
    # ------------------------------------------------------- per-file cache
    #
    # A WHOLE-CORPUS FINGERPRINT CANNOT HIT HERE, EVER.
    #
    # `plant_bugs` rewrites twenty files before every run and reverts them
    # after, so twenty mtimes change and the corpus fingerprint changes with
    # them. Caching across that would not merely be stale, it would be fatal:
    # the index would hold pre-plant bytes and the buggy line would not exist
    # in it at all. The fingerprint was right; the GRANULARITY was wrong.
    #
    # So the unit is the file. 18,448 of 18,468 are byte-identical between two
    # runs and are read back instead of re-tokenised; the twenty that changed
    # are re-read because their mtime says so.
    def _fcache_path(self):
        return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            f".c2e_web_files_{SCHEMA}.pkl")

    def _fcache_load(self):
        try:
            with open(self._fcache_path(), "rb") as fh:
                return pickle.load(fh)
        except Exception:                                     # noqa: BLE001
            return {}

    def _fcache_save(self, d):
        try:
            tmp = self._fcache_path() + ".tmp"
            with open(tmp, "wb") as fh:
                pickle.dump(d, fh, protocol=4)
            os.replace(tmp, self._fcache_path())
        except Exception:                                     # noqa: BLE001
            pass

    # ------------------------------------------------------------- cache
    @staticmethod
    def fingerprint_of(files, cooc=True):
        """Identity of a build: the file list with sizes and mtimes, the
        schema, and whether co-occurrence was included. Any change to the
        corpus or the tokeniser invalidates it, which is the point -- a stale
        index is worse than a slow one, because it is silently wrong."""
        h = hashlib.sha1()
        h.update(f"{SCHEMA}|{int(bool(cooc))}|{len(files)}".encode())
        for f in files:
            try:
                st = os.stat(f)
                h.update(f"{f}|{st.st_size}|{int(st.st_mtime)}".encode())
            except OSError:
                h.update(f"{f}|?".encode())
        return h.hexdigest()[:16]

    def fingerprint(self, files):
        """Identity of a build: the file list, their sizes and mtimes, the
        schema, and whether co-occurrence was included. Any change to the
        corpus or to the tokeniser invalidates it, which is the point -- a
        stale index is worse than a slow one, because it is silently wrong."""
        return self.fingerprint_of(files, self._cooc_built)

    def save(self, path):
        with open(path, "wb") as fh:
            pickle.dump({
                "schema": SCHEMA, "files": self.files, "lines": self.lines,
                "lindex": dict(self.lindex), "post": dict(self.post),
                "vocab": self.vocab, "part": dict(self.part),
                "whole": dict(self.whole), "adj": dict(self.adj),
                "cooc": dict(self.cooc), "n_win": self.n_win,
                # `post` is not stored: it is derivable from `lines` in under a
                # second and costs 5 MB of the 9 that are left. `scope`/`owner`
                # are not stored because they are not built in this mode.
                "swapctx": {k: dict(v) for k, v in self.swapctx.items()},
                "omitctx": {k: dict(v) for k, v in self.omitctx.items()},
                "numctx": {k: dict(v) for k, v in self.numctx.items()},
                "kw_ident": sorted(self.kw_ident),
                "df": self.df,
                "contains": dict(self.contains),
                "container": dict(self.container),
                "scope_files": dict(self.scope_files),
                "fscope": dict(self.fscope), "pscope": dict(self.pscope),
                "cooc_built": self._cooc_built,
            }, fh, protocol=4)

    @classmethod
    def load(cls, path):
        with open(path, "rb") as fh:
            d = pickle.load(fh)
        if d.get("schema") != SCHEMA:
            raise ValueError("schema changed")
        # A cache missing a table is worse than no cache: everything that reads
        # it silently scores zero. Refuse it.
        for req in ("lines", "lindex", "whole", "swapctx", "omitctx", "numctx", "df"):
            if req not in d:
                raise ValueError(f"cache predates {req!r}; rebuilding")
        w = cls()
        w.files, w.lines, w.n_win = d["files"], d["lines"], d["n_win"]
        w.vocab = d["vocab"]
        w._cooc_built = d.get("cooc_built", True)
        for name in ("lindex", "whole", "adj", "cooc", "contains",
                     "container", "scope_files", "fscope", "pscope"):
            tab = getattr(w, name)
            tab.update(d.get(name, {}))
        for k, v in d.get("swapctx", {}).items():
            w.swapctx[k] = Counter(v)
        for k, v in d.get("omitctx", {}).items():
            w.omitctx[k] = Counter(v)
        for k, v in d.get("numctx", {}).items():
            w.numctx[k] = Counter(v)
        w.kw_ident = set(d.get("kw_ident", ()))
        w.df = d.get("df", Counter())
        for lid, (fi, li, seq) in enumerate(w.lines):    # rebuild `post`
            for t in set(seq):
                if len(w.post[t]) < 40000:
                    w.post[t].append((fi, li))
        return w

    def pmi(self, a, b):
        ca, cb = self.vocab.get(a, 0), self.vocab.get(b, 0)
        cab = self.cooc.get(a, {}).get(b, 0)
        if not (ca and cb and cab):
            return 0.0
        n = max(1, self.n_win)
        p = (cab / n) / ((ca / n) * (cb / n))
        return math.log(p) if p > 0 else 0.0

    def neighbours(self, tok, k=12):
        """Top-k by PMI, damped by evidence. Without the damping a pair seen
        twice outranks a pair seen four hundred times."""
        out = [(b, self.pmi(tok, b) * (c / (c + 5.0)))
               for b, c in self.cooc.get(tok, {}).items()]
        out.sort(key=lambda kv: -kv[1])
        return out[:k]

    def bridge(self, word, k=6):
        """WordNet lemmas of `word` that this corpus actually speaks.

        On demand, not prebuilt: the words a user types are unknowable at build
        time, and walking 150k lemmas to catch six per query is the wrong
        trade. An earlier version prebuilt this over the CORPUS vocabulary --
        exactly the words that need no bridge -- and reported 0% seam traffic
        as a result.
        """
        if word in self._bridge:
            return self._bridge[word]
        out = {}
        # MORPHOLOGY FIRST, AND IT NEVER DEPENDS ON AN OPTIONAL PACKAGE.
        #
        # On ha_core WordNet returned zero for all 133 words traced -- nltk or
        # its corpus is not installed there and the failure was swallowed by a
        # bare `except: pass`, so nothing in the log said the seam was dead.
        # `gives`/`give`, `comes`/`come`, `finishes`/`finish`, `drops`/`drop`
        # are the cheapest real bridge there is and they need no dependency.
        for v in _morph(word):
            if v != word and (v in self.vocab or v in self.whole):
                out[v] = max(out.get(v, 0.0), 0.9)
        try:
            from nltk.corpus import wordnet as wn
            for syn in wn.synsets(word):
                for lem, w in ([(l, 1.0) for l in syn.lemmas()] +
                               [(l, 0.5) for h in syn.hypernyms()
                                for l in h.lemmas()]):
                    for piece in lem.name().lower().replace("_", " ").split():
                        if piece == word:
                            continue
                        if piece in self.vocab or piece in self.whole:
                            out[piece] = max(out.get(piece, 0.0), w)
        except Exception as e:                                # noqa: BLE001
            if not Web._warned_wordnet:
                Web._warned_wordnet = True
                print(f"  !! WORDNET UNAVAILABLE ({e.__class__.__name__}: {e}). "
                      f"The English->code seam is running on morphology only. "
                      f"Fix with:  pip install nltk  &&  "
                      f'python -c "import nltk;nltk.download(\'wordnet\')"',
                      flush=True)
        out = dict(sorted(out.items(), key=lambda kv: -kv[1])[:k])
        self._bridge[word] = out
        return out

    def land(self, terms, k_syn=6, k_cooc=12):
        """User words -> code tokens. Returns {token: weight}."""
        seam, out = {}, {}
        for t in terms:
            t = t.lower()
            if t in self.vocab or t in self.whole:
                seam[t] = 1.0                               # rule one
            else:
                for w, sw in self.bridge(t, k_syn).items():  # rule two
                    seam[w] = max(seam.get(w, 0.0), sw)
        out.update(seam)
        # a word piece pulls in the identifiers that contain it
        for t, base in list(seam.items()):
            for ident in sorted(self.whole.get(t, ()))[:6]:
                out[ident] = max(out.get(ident, 0.0), base * 0.8)
        for t, base in list(out.items()):
            for nb, sc in self.neighbours(t, k_cooc):
                if sc > 0:
                    out[nb] = max(out.get(nb, 0.0),
                                  base * 0.5 * min(1.0, sc / 8))
        return out

    def stated(self, terms, max_df=0.02):
        """The landed tokens that are SPECIFIC -- rare enough to be a lead.

        `+`, `==`, `value`, `time` are in half the corpus and name nothing.
        `netatmo`, `quoprimime`, `row_offset` occur in a handful of files and
        are the only part of a symptom that says WHERE. Requiring a stated
        term when one exists, and requiring none when it does not, is the
        difference between "the user named something" and "the user only
        described a shape".

        TAKES THE USER'S OWN TERMS, NOT THE LANDED SET. Passing `landed` here
        was wrong and measurably so: expansion injects thousands of rare
        identifiers, every one of them passes a rarity test, and "must contain
        a stated term" silently became "must contain one of a thousand
        identifiers the user never typed". Reachability fell from 7/20 to 2/20.
        `email` is stated; `email_header_fields` is something this file
        inferred, and inference is not testimony.
        """
        n = max(1, len(self.files))
        out = set()
        for t in terms:
            if t in KEYWORD or t in PUNCT:
                continue          # structure is never what the user NAMED
            if t in self.post and len(self.post[t]) / n <= max_df:
                out.add(t)
            elif 0 < len(self.scope_files.get(t, ())) / n <= max_df:
                # A word that names a place but is never written in a body:
                # `netatmo` is a directory, not an identifier. It is the most
                # specific thing a user ever says and it used to be discarded
                # for not being in a posting list.
                out.add(t)
        return out

    def emit(self, landed, shape=None, terms=None, n=5, run=8, min_support=0,
             max_seeds=4000, scope_seed=True, scope_must=True):
        """Find REAL runs of source the query supports. Nothing is invented.

        The algorithm you described: seed on a landed token, look at the next
        `run` lines, count how many distinct landed tokens they contain, and
        keep the run if enough of them do -- otherwise abandon it and move to
        the next seed. What comes out is code that exists, at a location that
        can be opened.

        `min_support` is what makes this different from ordinary retrieval. One
        landed token in a window is meaningless -- in a corpus this size,
        thousands of windows contain any given token. Requiring several
        DISTINCT landed tokens inside one short run is the sustained-similarity
        test, and it is much harder to hit by accident than a single match.
        """
        if not landed:
            return []
        must = self.stated(terms or ())
        # Seed from the rarest landed tokens first: a token in 40,000 places is
        # not a lead, and walking it first spends the whole budget on the least
        # informative evidence. When the user stated something, seed only on
        # those -- there is no reason to walk `value` when they said `netatmo`.
        pool = must or {w for w in landed if w in self.post}
        seeds = sorted(((w, landed.get(w, 1.0)) for w in pool
                        if w in self.post or w in self.scope_files),
                       key=lambda kv: (len(self.post.get(kv[0], ())), -kv[1]))
        # FIX 1 -- SEED BY SCOPE, NOT ONLY BY POSTING LIST.
        #
        # A posting list holds the lines where the token literally appears.
        # `asyncio` appears in the PATH of 33 files and in the body of almost
        # none of them, so seeding on the posting list never visits the window
        # that has the bug. Measured: the true window was never even scored in
        # 14 of 20 cases. When the user names a scope, every window in the
        # files it owns is a seed.
        scope_sites = []
        for tok in (must or ()) if scope_seed else ():
            for fi in sorted(self.scope_files.get(tok, ())):
                scope_sites.append((tok, fi))
        seen, scored, budget = set(), [], max_seeds

        def _sites(tok):
            for fi, li in self.post.get(tok, ()):
                yield fi, li
            for t2, fi in scope_sites:
                if t2 != tok:
                    continue
                nl = self._nlines(fi)
                for li in range(0, nl, run):
                    yield fi, li

        for tok, _ in seeds:
            for fi, li in _sites(tok):
                if budget <= 0:
                    break
                budget -= 1
                key = (fi, li // run)
                if key in seen:
                    continue
                seen.add(key)
                text = self._read(fi, li, run)
                if text is None:
                    continue
                toks = list(line_tokens(text))
                tset = set(toks)
                # SHAPE IS THE REQUIREMENT. WORDS ARE ONLY REQUIRED WHEN THE
                # USER STATED ONE.
                #
                # This was backwards: it demanded two landed WORDS and treated
                # the operators as a tie-break. But a vague symptom carries
                # almost no nouns and its whole content is the shape -- "off by
                # one" IS `+ - < >= #num`, and there is nothing else in it. The
                # old order rejected 13 of 20 true windows for holding fewer
                # than two landed words, before shape was ever consulted.
                if shape and not (shape & tset):
                    continue                       # wrong shape: abandon
                # Punctuation shapes a window; it never votes on one. Its
                # weight is 0.0, so it is excluded here rather than summed to
                # nothing 40 times.
                have = {t for t in toks if t in landed and is_word(t)}
                # FIX 2 -- A STATED TERM IS SATISFIED BY THE PATH TOO.
                #
                # This demanded the stated word appear in the eight lines. The
                # stated word is usually a module name, which lives in the
                # path; `asyncio/subprocess.py` says `asyncio` in its name and
                # nowhere in the body. Ten of twenty true windows were thrown
                # out here. Same defect as the extractor omitting the path,
                # in a second place.
                if must and not (must & tset) and not (
                        scope_must and (must & self.fscope[fi])):
                    continue                       # a stated term is missing
                if len(have) < min_support:
                    continue
                # WEIGHT SUPPORT BY RARITY, and rank on that rather than on
                # how MANY tokens matched. Counting alone made a window
                # supported by five ubiquitous tokens beat one supported by
                # three rare ones -- so "row too many" returned time-formatting
                # code, because `time` landed and `time` is in every file.
                # A window that contains `too_many_requests` and `row_offset`
                # is real evidence; one that contains `time` and `date_time`
                # is a coincidence with good manners.
                # Shape density counts: a window with three of the implied
                # operators is more the right shape than one with a single `+`.
                sh = len(shape & tset) if shape else 0
                w = sum(landed[t] * self.idf(t) * tok_weight(t)
                        for t in have) + 0.75 * sh
                scored.append((w, len(have), fi, li, text))
            if budget <= 0:
                break
        scored.sort(key=lambda r: -r[0])
        return scored[:n]

    def _ctx(self, table, left, right, min_seen, fam=None):
        """The corpus's habit here, backing off when the pair is unseen.

        Exact pair first -- it is the sharpest evidence. If the corpus has
        never written that pair often enough to have a habit, ask what it puts
        after `left`, then what it puts before `right`. A backed-off context
        is weaker evidence, so the caller discounts it.
        """
        for key, discount in (((left, right), 1.0),
                              ((left, "*"), 0.6),
                              (("*", right), 0.6)):
            ctx = table.get(key)
            if not ctx:
                continue
            tot = (sum(ctx.get(a, 0) for a in fam) if fam
                   else sum(ctx.values()))
            if tot >= min_seen:
                return ctx, tot, discount
        return None, 0, 0.0

    def oddity_parts(self, seq, min_seen=8, max_p=0.15, nums=True):
        """Every position where this line disagrees with its own codebase.

        Returns (parts, hits): one surprise value per surprising position and
        `(position, token, probability, what_is_usual)` for each. `oddity`
        reduces the parts; keeping them apart lets a caller decide whether a
        line's disagreement is its sum, its worst position, or its rate.

        THREE QUESTIONS, ONE SHAPE. For a slot between two neighbours, what
        does the corpus usually put there?
          omitctx  a keyword present where the corpus writes nothing, or
                   nothing where it writes a keyword (`not`, `await`)
          swapctx  an operator or boolean where the corpus writes another
                   (`<=` for `<`, `true` for `false`)
          numctx   a numeric literal where the corpus writes a different one
                   (`= 1;` where it writes `= 0;`)
        String pieces (`SPiece`) are prose and take part in none of them.
        """
        parts, hits = [], []
        n = len(seq)
        # WHAT IS MISSING. Checked on adjacent pairs, because the token this
        # bug removes leaves no position behind to inspect.
        kwi = self.kw_ident
        # WHAT IS MISSING. Checked on adjacent pairs, because the token this
        # bug removes leaves no position behind to inspect: between `a` and
        # `b` the corpus usually writes a keyword, and this line does not.
        for i in range(n - 1):
            a, b = seq[i], seq[i + 1]
            if isinstance(a, SPiece) or isinstance(b, SPiece):
                continue
            if b in OMITTABLE or a in OMITTABLE:
                continue              # no gap here; the present check below
            ctx, tot, disc = self._ctx(self.omitctx, _ctxtok(a), _ctxtok(b),
                                       min_seen)
            if not ctx:
                continue
            p = ctx.get(GAP, 0) / tot
            if p <= max_p:
                usual = max((x for x in ctx if x != GAP),
                            key=lambda x: ctx[x], default="?")
                hits.append((i, "(nothing)", p, usual))
                parts.append(disc * -math.log(max(p, 1.0 / (tot + 1))))
        # WHAT IS PRESENT THAT USUALLY IS NOT. `is None` became `is not None`:
        # between `is` and `none` the corpus writes nothing nine times in ten.
        #
        # EXACT PAIR ONLY. The first version asked the backed-off question --
        # "how often does `as` follow `)`" -- to which the answer for every
        # keyword is "rarely", and 421 of 8,905 lines were surprises, none of
        # them bugs. A keyword is a surprise where it sits only if the corpus
        # has a habit for THAT slot, both neighbours known.
        for i in range(1, n - 1):
            t = seq[i]
            if t not in OMITTABLE or t in kwi or isinstance(t, (SPiece, CapKw)):
                continue
            if isinstance(seq[i - 1], SPiece) or isinstance(seq[i + 1], SPiece):
                continue
            ctx = self.omitctx.get((_ctxtok(seq[i - 1]), _ctxtok(seq[i + 1])))
            if not ctx:
                continue
            tot = sum(ctx.values())
            if tot < min_seen:
                continue
            p = ctx.get(t, 0) / tot
            if p <= max_p:
                usual = max((x for x in ctx if x != t),
                            key=lambda x: ctx[x], default="?")
                hits.append((i, t, p, "(nothing)" if usual == GAP else usual))
                parts.append(-math.log(max(p, 1.0 / (tot + 1))))
        for i in range(1, n):
            t = seq[i]
            if isinstance(t, (SPiece, CapKw)):
                continue
            l = _ctxtok(seq[i - 1])
            r = _ctxtok(seq[i + 1]) if i + 1 < n else "$"
            if isinstance(t, NumTok):
                if not nums:
                    continue
                ctx, tot, disc = self._ctx(self.numctx, l, r, min_seen)
                if not ctx:
                    continue
                p = ctx.get(t.val, 0) / tot
                usual = max(ctx, key=lambda x: ctx[x])
                #: ONLY WHERE THE CORPUS HAS A HABIT. `c == 43`, `c == 45`,
                #: `c == 47` in a tokenizer are each rare and none is wrong;
                #: a value is a surprise only where one value dominates the
                #: slot (`= 0;` in 55 of 71) and this line writes another.
                if p <= max_p and ctx[usual] / tot >= 0.5 and usual != t.val:
                    hits.append((i, t.val, p, usual))
                    parts.append(disc * -math.log(max(p, 1.0 / (tot + 1))))
                continue
            if t not in SWAPPABLE:
                continue
            ctx0 = self.swapctx.get((l, r)) or {}
            fam = [x for x in ctx0 if x in SWAPPABLE] or [t]
            ctx, tot, disc = self._ctx(self.swapctx, l, r, min_seen, fam=fam)
            if not ctx:
                continue                 # the corpus has no habit here
            p = ctx.get(t, 0) / tot
            if p <= max_p:
                fam2 = [x for x in ctx if x in SWAPPABLE] or fam
                usual = max(fam2, key=lambda x: ctx.get(x, 0))
                if usual == t:
                    continue
                hits.append((i, t, p, usual))
                parts.append(disc * -math.log(max(p, 1.0 / (tot + 1))))
        return parts, hits

    @staticmethod
    def reduce_odd(parts, seq, red="sum"):
        """One number from a line's surprises.

            sum   a long line has more room to accumulate
            max   ONE token is wrong -- which is what a planted bug is
            mean  average surprise per surprising position
            rate  total surprise per token of line
        """
        if not parts:
            return 0.0
        if red == "max":
            return max(parts)
        if red == "mean":
            return sum(parts) / len(parts)
        if red == "rate":
            return sum(parts) / max(1.0, len(seq))
        return sum(parts)

    def oddity(self, seq, min_seen=8, max_p=0.15):
        """How much does this line disagree with its own codebase?

        For every swappable position, ask what the corpus normally puts
        between the same two neighbours. A token the repo chooses 2% of the
        time in that exact context is the kind of line worth reading; one it
        chooses 90% of the time is ordinary.

        Returns (score, [(position, token, probability, what_is_usual)]).
        No query, no symptom, no vocabulary from the user. The codebase votes
        against its own outlier.
        """
        parts, hits = self.oddity_parts(seq, min_seen=min_seen, max_p=max_p)
        return self.reduce_odd(parts, seq), hits

    def improbable(self, only=None, n=25, max_lines=1):
        """The lines this codebase is most surprised by, inside a scope.

        This is the whole localiser without a query: narrow to the component
        the user named, then rank by disagreement with the corpus. It cannot
        be fooled by a symptom whose words never appear in the code, because
        it never reads them.
        """
        out = []
        for lid, (fi, li, seq) in enumerate(self.lines):
            if only is not None and fi not in only:
                continue
            if len(seq) < 3 or self.is_test(fi):
                continue
            if seq[0] in ("import", "from", "class"):
                continue
            sc, hits = self.oddity(seq)
            if sc > 0:
                out.append((sc, fi, li, hits))
        out.sort(key=lambda r: -r[0])
        return out[:n]

    def files_with(self, tok):
        """How many files contain this token -- the real count, not `post`'s."""
        return self.df.get(tok, len(self.post.get(tok, ())))

    def idf(self, tok):
        """Rarity of a token across the corpus, floored at 1 occurrence."""
        n = max(1, len(self.files))
        df = min(n, max(1, self.files_with(tok)))
        return math.log(n / df) + 1.0

    def _nlines(self, fi):
        n = self._nl.get(fi)
        if n is None:
            try:
                n = len(open(self.files[fi], encoding="utf-8",
                             errors="replace").read().splitlines())
            except Exception:                                 # noqa: BLE001
                n = 0
            self._nl[fi] = n
        return n

    def _read(self, fi, li, run):
        try:
            lines = open(self.files[fi], encoding="utf-8",
                         errors="replace").read().splitlines()
        except Exception:                                     # noqa: BLE001
            return None
        return "\n".join(lines[li: li + run])

    def scope_of(self, terms, max_share=0.25, max_files=500, symptom="",
                 min_spec=0.05):
        """Which files did the user NAME? Returns a file-index set.

        THE USER NAMES THE COMPONENT FIRST. Choosing the SMALLEST matching
        scope looked principled and was systematically wrong: it preferred a
        rare accident over the thing the complaint is about.

            my habitica comes up empty ...      -> `connected` (4 files)
            my netdata crashes instead of ...   -> `handling`  (1 file)
            my nibe heatpump an error escapes   -> `error`     (11 files)
            my homeassistant ... no matter what -> `matter`    (60 files)

        Every one of those filtered the search to a few files that could not
        contain the bug, and all five cases that produced NOTHING were of this
        kind. Order of mention settles it in one line of code: the subject of
        the sentence comes first, and everything after it describes what went
        wrong. `habitica` beats `connected` because the user said it first.
        """
        n = max(1, len(self.files))
        low = re.sub(r"[^a-z0-9]+", " ", (symptom or "").lower()).split()
        pos = {w: i for i, w in enumerate(reversed(low))}     # first wins
        # ONLY THE SUBJECT OF THE SENTENCE NAMES THE COMPONENT.
        #
        # Order of mention already decided WHICH candidate wins. What it did
        # not do is stop the search continuing down the sentence when the
        # first one was rejected -- and everything after the subject is the
        # user describing the SYMPTOM, not naming code. On ansible that is
        # every held-out failure:
        #
        #   my ansible one bad input and the whole run stops dead
        #     ansible  -> matches all 1825 files, over the share guard, out
        #     one      -> matches test/.../one.py, 3 files            -> WINS
        #
        #   my ansible the total is never quite right
        #     right    -> matches one file                            -> WINS
        #
        # The search for the bug then ran over a single file named `right.py`.
        # Pool sizes in the log say it plainly: "0 of 4 scored".
        #
        # A first attempt filtered these by comparing how often a word is in a
        # PATH against how often it is a TOKEN. That failed, and the way it
        # failed is worth keeping: code does not write `one`, it writes
        # `check_required_one_of`, so the token count for an ordinary English
        # word is near zero and its ratio came out looking like a name's.
        #
        # The rule that works needs no statistic. Take the FIRST name the user
        # said and no other. If it is too broad to narrow anything, look for
        # it deeper in the tree; if it is still too broad, search everything.
        # Never move on to a later word, because a later word is the
        # complaint.
        first = None
        for t in terms:
            if len(t) < 3:
                continue
            if self.path_files(t):
                if first is None or pos.get(t, -1) > pos.get(first, -1):
                    first = t
        if first is None:
            return set(), set()
        fs = self.path_files(first)
        # NO CAP ON HOW BIG A NAMED COMPONENT MAY BE.
        #
        # There used to be two: a share guard (a quarter of the corpus) and an
        # absolute one (500 files). Both encode a guess about how large a
        # component is, and there is no way to know that -- `plugins` is a
        # few hundred files in ansible and absent from ha_core; `modules` is
        # 244 here and would be thousands elsewhere.
        #
        # What the cap actually bought was harm. Crossing it sent the name to
        # `deep_scope`, which returns the DEEPEST occurrence that fits -- and
        # the deepest occurrence of a common directory name is the most
        # obscure one. `plugins` came back as ONE file, `module` as eight,
        # `utils` as seven, and the search for the bug then ran over zero
        # candidate lines. That is the same "smallest scope wins" error this
        # file already learned once, reintroduced in a fallback.
        #
        # If the user named it, it is the scope. However many files that is.
        return fs, {first}



    def path_specificity(self, word):
        """Is this word a NAME in this repo, or just a word?

        Files whose PATH carries it, over files whose TEXT carries it. A
        component name approaches 1.0 -- it is written in the files it names.
        An English word approaches 0.0 -- it is written everywhere, and lands
        in a path only by accident. Derived per repo; nothing is listed here.
        """
        inpath = len(self.pscope.get(word, ()))
        if not inpath:
            return 0.0
        intext = self.files_with(word)
        if intext <= 0:
            return 1.0                     # in paths, never in text: a name
        return inpath / max(inpath, intext)

    def path_files(self, word):
        """Files whose PATH carries this word, read from the paths themselves.

        NOT from `pscope`. The build prunes that table:

            for pw in [s for s, fs in pscope.items() if len(fs)/n_f > 0.2]:
                pscope.pop(pw, None)

        which DELETES any path word owning more than a fifth of the corpus.
        On ha_core that is harmless -- no component is a fifth of eighteen
        thousand files. On ansible it removes `plugins`, `modules`,
        `module_utils` and `ansible` itself, so by query time the component
        the user named does not exist, and the scope falls through to
        whatever ordinary word survived: `one`, matching `test/.../one.py`.
        The log shows the search then running over four candidate lines.

        The prune was written to stop the checkout directory being a scope
        word matching every file, which is real -- but deleting the entry
        throws away information the query stage needs to make that judgement
        itself. `scope_of` already has both guards and `deep_scope`. So read
        the paths directly and let it decide. No table, no rebuild.
        """
        if word in self._pathcache:
            return self._pathcache[word]
        out = set()
        for fi, f in enumerate(self.files):
            segs = f.replace(os.sep, "/").lower()[:-3].split("/")
            if word in segs:
                out.add(fi)
            else:
                for sg in segs:
                    if word in split_ident(sg):
                        out.add(fi)
                        break
        if len(self._pathcache) < 4096:
            self._pathcache[word] = out
        return out

    def deep_scope(self, word, max_files=500):
        """Files where `word` is a path segment BELOW the shallowest one.

        Used only to rescue a name the share guard rejected. Returns the
        smallest non-empty set found at any depth greater than the word's
        minimum depth, so a root package name falls through to the component
        of the same name rather than to nothing.
        """
        key = (word, max_files)
        if key in self._deepcache:
            return self._deepcache[key]
        at = {}
        for fi, f in enumerate(self.files):
            segs = f.replace(os.sep, "/").lower().split("/")[:-1]
            for d, sg in enumerate(segs):
                if sg == word or word in split_ident(sg):
                    at.setdefault(d, set()).add(fi)
        out = set()
        if at:
            shallowest = min(at)
            deeper = [d for d in at if d > shallowest]
            for d in sorted(deeper, reverse=True):
                if 0 < len(at[d]) <= max_files:
                    out = at[d]
                    break
        if len(self._deepcache) < 4096:
            self._deepcache[key] = out
        return out

    def is_test(self, fi):
        """Is this file a test? A PLANTED DEFECT IS NEVER IN ONE.

        `select_seq` already demoted tests. `compose` -- the function the
        `--select` path actually calls -- did not, and in the ha_core trace
        28 of the 60 top-3 candidates were `tests/components/.../test_*.py`.
        Those slots are unrecoverable: the true line cannot be printed in a
        slot a test already holds.
        """
        r = self.files[fi].replace(os.sep, "/").lower()
        return "/tests/" in r or "/test_" in r or r.endswith("/conftest.py")

    def func_of(self, fi):
        """line index -> the innermost def/class it sits in, for one file.

        The walk itself is `func_map`, module level, so that the same code can
        also be run over text that is not on disk. Cached per file index.
        """
        m = self._funcmap.get(fi)
        if m is not None:
            return m
        try:
            src = open(self.files[fi], encoding="utf-8",
                       errors="replace").read().splitlines()
        except OSError as _ex:
            #: A FILE THAT CANNOT BE READ IS NOT A FILE WITH NO FUNCTIONS.
            #:
            #: This returned an empty map, so every line in that file mapped
            #: to "" and `_collapse` dropped it as module-level. Forty-one
            #: thousand scored lines can vanish that way and the only symptom
            #: is an empty pool -- which `rig` then records as rank 1, the
            #: best possible. Once per process, with the path, because the
            #: path is the whole diagnosis: the index stores what it walked,
            #: and if that spelling cannot be opened HERE, nothing downstream
            #: works and nothing else says so.
            if not _FUNCMAP_FAILED:
                _FUNCMAP_FAILED.append(1)
                print(f"  !! cannot read {self.files[fi]!r} to find its "
                      f"functions ({_ex}) -- every line in it will be dropped "
                      f"as module-level", flush=True)
            src = []
        m = polyglot_func_map(src, self.files[fi])
        self._funcmap[fi] = m
        return m

    def error_names(self, only=None, cap=40):
        """The exception types THIS repo actually uses. Not a fixed list.

        `indexerror`, `typeerror`, `keyerror` are identifiers in the token
        stream like any other, so the corpus can be asked which ones it has
        instead of being told.
        """
        if self._errs is None:
            self._errs = sorted(
                (t for t in self.vocab
                 if t.endswith(("error", "exception", "exit", "interrupt"))
                 and len(t) > 5),
                key=lambda t: -self.vocab[t])
        inside = self.scope_idents(only) if only else None
        out = [t for t in self._errs
               if inside is None or t in inside]
        return out[:cap] or self._errs[:cap]

    #: THE PYTHON TOKENS WORTH BRIDGING TO. This list is a fact about the
    #: LANGUAGE -- these are its keywords and comparison operators -- not a
    #: fact about any bug generator. The ENGLISH that reaches each of them is
    #: never written here; it is derived from the repo in `derive_bridge`.
    STRUCTURE = tuple(sorted(KEYWORD | set(LANG.operators))) + ("#num", "#str")
    #: `#str` IS BACK IN THE FLOOR, AND IT HAS TO BE.
    #:
    #: Taking it out cut the median list 4,326 -> 3,088 and lost three cases,
    #: measured on ansible:
    #:
    #:   remote_sha1 = put_output.get("Path")
    #:   if (nodename := mount_info.get("attributes")):
    #:   f"Failed to update cache after {retry - 1} due "
    #:
    #: `#str` was the ONLY floor token any of them had -- the last tokenises
    #: to `f #str` entire. The content extraction above did give them `path`
    #: and `attributes`, but the complaints were "quotes me a number from a
    #: different item" and "the label and the value do not match", which reach
    #: neither. The content is in the web; the English still cannot get to it.
    #:
    #: So this is the same trade as every other filter tried here: 10% off the
    #: list for three cases off presence. Presence is the floor the ranking
    #: work will be built on, so it wins. What the extraction buys regardless
    #: is that `get("PYTHONUSERBASE")` and `get("PYTHONUSERBAS")` are no
    #: longer the same token sequence.

    def morphemes(self, min_count=3):
        """The project's own list of word-pieces, for splitting run-together
        names. No external dictionary: the pieces the corpus ALREADY produces
        by splitting on `_` and camelCase are exactly the vocabulary needed to
        segment the names that have neither.
        """
        if self._morphemes is None:
            c = Counter()
            for tok in self.vocab:
                if tok[:1].isalpha():
                    for pc in split_ident(tok):
                        c[pc] += 1
            self._morphemes = {p for p, n in c.items()
                               if len(p) >= 3 and n >= min_count}
        return self._morphemes

    def segment(self, name, maxparts=4):
        """`indexerror` -> [index, error]. Longest-match over the project's own
        morphemes, fewest pieces wins.

        `split_ident` breaks on `_` and camelCase only, so `indexerror`,
        `typeerror`, `getuserbase` and `namedtuple` stayed single opaque
        pieces. That mattered: the whole exception family is unreachable
        without it, because the only English inside `except IndexError :` is
        the `error` hiding in the middle of a word.
        """
        if name in self._segcache:
            return self._segcache[name]
        words, n = self.morphemes(), len(name)
        best = [None] * (n + 1)
        best[0] = []
        for i in range(1, n + 1):
            for j in range(max(0, i - 14), i):
                if best[j] is None:
                    continue
                w = name[j:i]
                if w in words and (best[i] is None
                                   or len(best[j]) + 1 < len(best[i])):
                    best[i] = best[j] + [w]
        out = best[n] if best[n] and len(best[n]) <= maxparts else []
        if len(self._segcache) < 200000:
            self._segcache[name] = out
        return out

    def pieces_of(self, tok):
        """Every English piece of one identifier, separators or not."""
        pcs = set(split_ident(tok))
        for p in list(pcs) or [tok]:
            pcs.update(self.segment(p))
        if not pcs:
            pcs.update(self.segment(tok))
        return {p for p in pcs if len(p) >= 3}

    def derive_bridge(self, min_lift=1.6, per_tok=40):
        """WHICH ENGLISH DOES *THIS REPO* PUT AROUND EACH PYTHON TOKEN?

        The hand-written lexicon this replaces was 62% words that `plant_bugs`
        itself emits -- I read the symptoms in a log and wrote entries for the
        words in them, which is fitting to one generator, not building a
        method. Audited honestly it was the same mistake as the INTENT table.

        The repo can be asked instead. Every line already knows its file and
        its position, and `self.lines` is stored in file-then-line order, so
        the nearest preceding `def`/`class` is recoverable in one pass with no
        new table and no schema change. Then:

            lines containing `return false`
              -> the functions they sit in: is_forking, has_key, can_read,
                 validate_config, check_unique_id
              -> `split_ident` those names: is, has, can, valid, check
              -> THOSE are the English this project associates with `false`

        Scored by lift, not raw count, so `get`/`async`/`self` -- which are
        near every token -- do not win. WordNet then carries the user's
        "reports off" to `enabled`/`active` and the seam closes without a
        single English word being typed by me.

        Returns {english_word: {token: strength}}.
        """
        if self._derived is not None:
            return self._derived
        want = set(self.STRUCTURE)
        near = {t: Counter() for t in want}      # token -> pieces around it
        base = Counter()                          # piece -> how often, anywhere
        cur_f, cur_pieces = -1, ()
        for fi, _li, seq in self.lines:
            if fi != cur_f:
                cur_f, cur_pieces = fi, ()
            if len(seq) > 1 and seq[0] in ("def", "class"):
                cur_pieces = tuple(self.pieces_of(seq[1]))
            # TWO SOURCES OF ENGLISH, NOT ONE.
            #
            # The enclosing function name says what a line is FOR. The
            # identifiers on the line itself say what it is ABOUT, and for the
            # exception family that is the only signal there is: the English
            # in `except IndexError :` is the `error` buried inside a word
            # that has no separator to split on. Segmentation is what exposes
            # it, and then `error -> except` is derived, never typed.
            here = set(cur_pieces)
            for t in seq:
                if t[:1].isalpha() and tok_class(t) == "ident":
                    here |= self.pieces_of(t)
            if not here:
                continue
            for pc in here:
                base[pc] += 1
            # A SHORT LINE IS ABOUT ITS TOKEN; A LONG ONE MENTIONS IT.
            #
            # `return false` is two tokens, and the function it sits in is
            # named for the question it answers -- is_/has_/can_/check_. The
            # same `false` inside a forty-token call says nothing about that
            # function at all. Weighting by how much of the line the token
            # occupies is what separates them, and without it `false` derived
            # to `getattr, domain, blocking, init` -- the generic names of
            # every function that happens to contain a False anywhere.
            share = 1.0 / max(1, len(seq) - 1)
            for t in want.intersection(seq):
                for pc in here:
                    near[t][pc] += share
        total = sum(base.values()) or 1
        out = defaultdict(dict)
        for t, ctr in near.items():
            tot_t = sum(ctr.values()) or 1
            scored = []
            for pc, n in ctr.items():
                if n < 8.0 or len(pc) < 3:
                    continue           # lift is noise below a real count
                lift = (n / tot_t) / max(base[pc] / total, 1e-9)
                if lift < min_lift:
                    continue
                # BOTH HALVES MATTER. Ranking by lift alone crowned pieces
                # that occur four times in one function (`verifiability` for
                # `false`); ranking by count alone crowns `get` and `self`,
                # which are near everything. The product asks for a piece that
                # is BOTH common around this token AND unusual away from it.
                scored.append((math.log(n) * math.log(lift), lift, pc))
            scored.sort(reverse=True)
            for _sc, lift, pc in scored[:per_tok]:
                out[pc][t] = min(1.0, lift / 4.0)
        self._derived = dict(out)
        return self._derived

    def land_struct(self, words, only=None, weight=0.55):
        """English -> Python STRUCTURE tokens. The last six lines' only hope.

        Returns {token: weight}. Everything here is a keyword or a corpus
        exception name, all of which `tok_weight` scores at or below 0.25, so
        these can put a line in the candidate list without distorting a rank.
        """
        out = {}
        derived = self.derive_bridge()
        for w in words:
            w = w.lower()
            # THE USER'S WORD, OR ANY WORD IT BRIDGES TO, MAY BE ONE THE REPO
            # PUTS AROUND A TOKEN. "reports off" is not in any code; `enabled`
            # and `active` are, and WordNet joins them.
            forms = {w} | set(self.bridge(w, 8))
            for f in forms:
                for t, strength in derived.get(f, {}).items():
                    if t in self.vocab:
                        out[t] = max(out.get(t, 0.0), weight * strength)
        # The exception types are corpus-derived already; fire them whenever
        # the derivation reached `except` or `raise`.
        if out.get("except", 0.0) or out.get("raise", 0.0):
            for e in self.error_names(only):
                out[e] = max(out.get(e, 0.0), weight * 0.6)
        # BACKOFF: THE SENTENCE DESCRIBES A FAILURE WE DO NOT RECOGNISE.
        #
        # "my corp blows and the device is unreachable rather than retrying"
        # is a crash, and no word in it is in the lexicon -- WordNet does not
        # join "blows" to "crash" either. The alternative to guessing at
        # phrasings (which is fitting to one bug generator, not fixing the
        # method) is to admit ignorance and widen: when a complaint names a
        # component but matches no failure vocabulary at all, land EVERY
        # structure token at a third of the weight. It cannot win a ranking at
        # that weight; it only stops the candidate list from being empty.
        # WIDEN ON LOW CONFIDENCE, NOT ONLY ON ZERO.
        #
        # "my corp blows and the device is unreachable rather than retrying"
        # is a crash, and nothing in it derives to `except`. But `device` does
        # derive to something, so an `if not out` guard never fired and the
        # sentence was treated as fully understood on the strength of one
        # irrelevant word. Thin evidence is not understanding.
        # A FLOOR UNDER PYTHON'S OWN VOCABULARY.
        #
        # Presence is the goal before ranking is. Every one of these tokens is
        # weakly relevant to every complaint about behaviour -- that is a fact
        # about the language, not about any bug generator -- so they sit at a
        # floor weight that cannot win a ranking (keywords weigh 0.25 in
        # `tok_weight`, and this is a tenth of the base) but does stop a line
        # made only of keywords from being unreachable.
        # THE FLOOR IS ONLY NEEDED WHEN THE DERIVATION DID NOT UNDERSTAND.
        #
        # Applied on every query it is what makes `return false` reachable --
        # and also what puts most of the scope in the candidate list. When
        # `derive_bridge` has already produced real structure tokens for this
        # complaint, the floor adds nothing but length.
        for t in self.STRUCTURE:
            if t in self.vocab:
                out.setdefault(t, weight * 0.1)
        if len(out) < 3 + len(self.STRUCTURE):
            # BACKOFF USES THE PROJECT, NOT A LIST I TYPED.
            #
            # `scope_vocab` -- mid-frequency identifiers from this component's
            # real code lines, tests excluded -- was written when you said
            # "generate vocab from project and swap dynamically", then
            # orphaned when the templates were deleted and called by nothing
            # since. It is the right thing to reach for when a complaint names
            # a component and nothing else in the sentence lands: widen with
            # what this component actually talks about.
            for t in self.scope_vocab(only, n=60) if only else ():
                out[t] = max(out.get(t, 0.0), weight * 0.3)
            for t in self.STRUCTURE:
                if t in self.vocab:
                    out[t] = max(out.get(t, 0.0), weight * 0.25)
        return out

    def scope_idents(self, only):
        """Every identifier that actually occurs in this component's lines.

        MEMOISED, BECAUSE ONE QUERY ASKS FOR IT THREE TIMES. This is a full
        pass over `self.lines` -- 0.56 s on a 125,719-line corpus, and more on
        an index-backed web where every line is decoded from the mmap as it is
        read. `land_english` computes it, then `hop_contains` computes the
        same thing again from inside `land_english`, and then `rig`'s
        `land_english` wrapper computes it a third time. Same `only`, same
        corpus, same answer, three passes.

        The result is a pure function of (`only`, the corpus), and the corpus
        cannot change inside a process. Callers only ever ask `x in inside`,
        so one shared set is safe; the cache is small and bounded because a
        query uses one or two scopes.
        """
        out = set()
        if not only:
            return out
        key = frozenset(only)
        cache = self.__dict__.get("_scope_cache")
        if cache is None:
            cache = self.__dict__["_scope_cache"] = {}
        hit = cache.get(key)
        if hit is not None:
            return hit
        for fi, _li, seq in self.lines:
            if fi in only:
                out.update(seq)
        #: BOUNDED. `scope_of` answers one scope per query and the whole-corpus
        #: scope is the other; anything past a handful means a caller is
        #: sweeping scopes and should not be holding all of them.
        if len(cache) >= 8:
            cache.clear()
        cache[key] = out
        return out

    def land_english(self, words, only=None, k_syn=8, per_piece=24,
                     hop=0.0, hops=1, both=False):
        """ENGLISH IN, PROJECT TOKENS OUT. This is the seam, used for real.

        Two bugs made this return six tokens on ha_core -- five of them the
        user's own words -- and both are corrected here.

        RULE ONE IS SCOPED NOW. "Do not expand a word the repo already speaks"
        was written for a 343-file corpus. At eighteen thousand files every
        ordinary English word is an identifier somewhere, so `empty`, `time`,
        `connected`, `first`, `result` all short-circuited and WordNet was
        never consulted at all. The rule only means anything if "speaks" means
        speaks HERE -- inside the component the user named, or as a genuinely
        rare corpus-wide name. Everything else gets bridged.

        THE SCOPE TEST USES THE SCOPE. It used to check the first sixty
        postings of an identifier, which for a corpus-wide name like `entry`
        are whatever files sort first and essentially never the thirty files of
        `habitica`. So `entry -> entry_id, config_entry, next_entry` was
        discarded every time. Now it tests against the set of identifiers that
        really occur in the scoped lines.
        """
        n_f = max(1, len(self.files))
        inside = self.scope_idents(only) if only else None
        seam = {}
        for w in words:
            w = w.lower()
            if len(w) < 3:
                continue
            here = (inside is not None and w in inside)
            rare = len(self.post.get(w, ())) / n_f <= 0.01
            if (here and rare) or (inside is None and rare and w in self.vocab):
                seam[w] = 1.0                     # rule one, scoped
                continue
            if w in self.vocab or w in self.whole:
                seam[w] = 0.9                     # keep it, but bridge as well
            for b, sw in self.bridge(w, k_syn).items():
                if len(b) < 3:
                    continue
                # RULE TWO, ALSO SCOPED. A WordNet sense that survives because
                # some unrelated corner of an eighteen-thousand-file repo uses
                # the word is not evidence: `set` bridges to `circle` and
                # `band`, and those only mean something if THIS component
                # speaks them.
                ok = (b in inside) if inside is not None else (
                    b in self.vocab or b in self.whole)
                if ok:
                    seam[b] = max(seam.get(b, 0.0), 0.7 * sw)
        out = dict(seam)
        for w, base in seam.items():
            for ident in sorted(self.whole.get(w, ())):
                if inside is not None and ident not in inside:
                    continue
                out[ident] = max(out.get(ident, 0.0), 0.9 * base)
                if len(out) > 4000:
                    break
        if hop > 0.0:
            out = self.hop_contains(out, only=only, weight=hop,
                                    hops=hops, both=both, cap=40000)
        for t, sw in self.land_struct(words, only=only).items():
            out[t] = max(out.get(t, 0.0), sw)
        return out

    def hop_contains(self, landed, only=None, weight=0.5, cap=4000, hops=1,
                     both=False):
        """ONE HOP THROUGH REAL CONTAINMENT. The `class` idea, wired up.

        `contains` and `container` were built from the parse tree, pickled
        every run, and READ BY NOTHING. They are the answer to "grabbing
        `inventory` should grab its index, its array, its counters" -- a class
        really does contain its methods and its `self.x`, and `declared_in`
        already knows it.

        Measured on the stand-in corpus, expanding every landed token:
        target-identifier reachability went 0/20 -> 14/20. It also took the
        landed set from ~300 tokens to ~6,000, a third of the whole
        vocabulary, which is why two things bound it here:

          * only CONTAINERS fan out. Hopping from all 300 landed words pulls
            in the members of every class any of them touched. Hopping from
            the handful that are actually classes or functions is the thing
            that was meant: the object's own parts.
          * the hop stays inside the component scope when there is one.

        Hopped tokens carry `weight` x the seed's score, so a name that came
        in by association can support a line but not win on its own.
        """
        inside = self.scope_idents(only) if only else None
        out = dict(landed)
        frontier = dict(landed)
        for _ in range(max(1, hops)):
            nxt = {}
            for t, base in sorted(frontier.items(), key=lambda kv: -kv[1]):
                names = set(self.contains.get(t, ()))
                if both:
                    # UPWARD TOO. A member names its container, and the
                    # container names its siblings. Downward-only reaches the
                    # parts of something the sentence named; upward reaches the
                    # thing a named part belongs to, which is how `errindex`
                    # gets you to `SnmpData` and then to `async_update`.
                    for cn in self.container.get(t, ()):
                        names.add(cn)
                        names |= set(self.contains.get(cn, ()))
                elif not names:
                    continue              # not a container: nothing to unpack
                for k in names:
                    if k in out or (inside is not None and k not in inside):
                        continue
                    if len(out) + len(nxt) >= cap:
                        out.update(nxt)
                        return out
                    nxt[k] = weight * base
            if not nxt:
                break
            out.update(nxt)
            frontier = nxt
        return out

    def scope_vocab(self, only, n=14):
        """The names that actually appear in this component's CODE.

        The first version of slot filling drew candidates from `contains` --
        which holds DECLARATION names -- sorted rarest first, and produced:

            habiticaconfigflow, mock_config_entry_with_subentry,
            habiticatasksensorentitydescription, test_lawn_mower,
            _schemaversion20migrator

        Class names and test fixtures. Not one of them can appear in a buggy
        line, so `if len ( test_lawn_mower ) < #num` matched nothing and forty
        five queries per case bought nothing.

        A bug lives among ORDINARY LOCALS -- `steps`, `times`, `msg`,
        `transaction`. Those are found by counting identifiers in the
        component's real lines, skipping its tests, and taking the MIDDLE of
        the frequency range: a name used once is a fixture, a name in every
        line is `self`, and the useful ones are in between.
        """
        if not only:
            return []
        cnt, nlines = Counter(), 0
        for fi, _li, seq in self.lines:
            if fi not in only:
                continue
            r = self.files[fi].replace(os.sep, "/").lower()
            if "/tests/" in r or "/test_" in r or r.endswith("conftest.py"):
                continue                      # a bug is never in a test
            nlines += 1
            for t in set(seq):
                if tok_class(t) == "ident" and len(t) > 2:
                    cnt[t] += 1
        if not nlines:
            return []
        hi = max(3, int(nlines * 0.20))       # `self`, `data`, `hass` live here
        out = [(c, t) for t, c in cnt.items() if 2 <= c <= hi]
        out.sort(key=lambda r: -r[0])
        return [t for _c, t in out[:n]]

    def rare_nouns(self, terms, max_share=0.005):
        """The user's own words, kept only if they are RARE here.

        "Is it in the corpus" was the rule on 343 files and is nearly a no-op
        on 18,468: every English word is some identifier somewhere, so `time`,
        `back`, `whole` and `thing` all survived and drowned `habitica`.
        Presence is not evidence at this scale; rarity is.
        """
        n = max(1, len(self.files))
        out = {}
        for t in terms:
            df = len({f for f, _ in self.post.get(t, ())}) or len(
                self.scope_files.get(t, ()))
            if df and df / n <= max_share:
                out[t] = df
        return out

    def gen_heads(self, landed, only=None, mass=0.5, boost=4.0):
        """WHAT WOULD THE WEB WRITE NEXT, GIVEN THE QUERY?

        For every token that occurs in this scope, the set of next-tokens that
        covers the top `mass` of probability -- with the query's landed tokens
        boosted, so the distribution is conditioned on the complaint rather
        than on the corpus alone.

        This is the table `gen_agree` reads. Built once per query: `landed` is
        fixed for a case, so the weighting is too, and the per-line test
        collapses to set membership.

        `adj` cannot be used: it is only built when `cooc=True`, and --select
        sets `need_cooc = not select`. So the counts come from the scoped
        lines directly -- a few hundred files, one pass, no rebuild.
        """
        nxt = defaultdict(Counter)
        for fi, _li, seq in self.lines:
            if only is not None and fi not in only:
                continue
            for i in range(len(seq) - 1):
                nxt[seq[i]][seq[i + 1]] += 1
        heads = {}
        for prev, ctr in nxt.items():
            scored = [(c * (1.0 + boost * landed.get(w, 0.0)), w)
                      for w, c in ctr.items()]
            tot = sum(x for x, _ in scored)
            if tot <= 0:
                continue
            scored.sort(reverse=True)
            acc, head = 0.0, set()
            for x, w in scored:
                head.add(w)
                acc += x
                if acc >= mass * tot:
                    break
            heads[prev] = head
        return heads

    def gen_agree(self, seq, heads, look=10):
        """How much of this line would the web have generated for this query?

        Walks the line. At each position the previous word gives a
        distribution; the position AGREES if the word actually there is inside
        the half of that distribution the query makes most likely. Positions
        whose previous word the scope has never followed are skipped rather
        than counted against -- absence of evidence is not disagreement.

        Returns (agreed / evaluated) over the first `look` tokens, or None
        when nothing could be evaluated.
        """
        ok = seen = 0
        for i in range(1, min(len(seq), look)):
            head = heads.get(seq[i - 1])
            if not head:
                continue
            seen += 1
            if seq[i] in head:
                ok += 1
        return (ok / seen) if seen else None

    def compose(self, landed, only=None, n=25, run=6, min_hit=2,
                min_frac=0.0, ctx=0, frac_w=0.0,
                min_gen=0.0, gen_look=10, close=0.0,
                boiler=0.0, boiler_n=60, func_p=None, prefer=None):
        """Build the line out of the landed tokens -- by finding the real ones.

        Nothing is invented. A composed chain of probable token pairs is a
        sequence that occurs in no file (`self = self = self`, measured 0/20),
        so the line this returns is one the repo actually contains: the run of
        source carrying the most, and the rarest, of what the English landed
        on. `oddity` then says which of those runs disagrees with the codebase.
        """
        #: THE SCAN, IN RUST, WHEN THE CRATE CAN ANSWER THE SAME QUESTION.
        #:
        #: THIS IS THE RIGHT SEAM AND `web_locator` WAS THE WRONG ONE. `rig`
        #: installs its own `compose` over this method: it applies the vocab
        #: linkers and `cohere`, folds STATE knobs into `kw`, calls THIS
        #: function, then runs `rescore` and records `STATE["_rows"]`,
        #: `STATE["_web"]` and `STATE["_n"]`. Hooking Rust in above that
        #: wrapper skipped every one of those -- `rescore` silently stopped
        #: applying, and `rig` died on `KeyError: '_web'` the moment the Rust
        #: path actually succeeded. Inside the method, the wrapper still runs
        #: and nothing downstream can tell which scan produced the rows.
        #:
        #: Only the knobs the crate implements are allowed through. Anything
        #: else -- `min_frac`, `ctx`, `min_gen`, `boiler`, `func_p` -- takes
        #: the Python scan, because a fast answer to a different question is
        #: the worst thing this file can return.
        if (min_frac <= 0.0 and not ctx and min_gen <= 0.0 and boiler <= 0.0
                and func_p is None):
            try:
                import rust_compose as _rc
                _r = _rc.compose(self, landed, only=only, n=n,
                                 min_hit=min_hit, prefer=prefer,
                                 verbose=False)
                if _r.rows is not None:
                    self.last_pool = len(_r.rows)
                    return _r.rows
                #: A SILENT FALLBACK IS A CORRECT ANSWER AND A USELESS
                #: DIAGNOSTIC. The reason was recorded in the timing table,
                #: which is printed when the call ENDS -- so a run that fell
                #: back to the Python scan and then took ten minutes doing it
                #: said nothing at all for those ten minutes, and looked hung.
                #: Once per process, at the moment it happens.
                if not _RUST_DECLINED:
                    _RUST_DECLINED.append(1)
                    print(f"  !! rust scan DECLINED: {_r.why} -- falling back "
                          f"to the Python line scan, which is the slow path "
                          f"({len(self.lines):,} lines x {len(landed):,} "
                          f"landed tokens)", flush=True)
            except ImportError:
                pass

        heads = self.gen_heads(landed, only=only) if min_gen > 0.0 else None
        seen_here = Counter()
        idx = {}
        for lid, (fi, li, seq) in enumerate(self.lines):
            if only is not None and fi not in only:
                continue
            # A BUG IS NEVER IN AN IMPORT OR A BARE DECLARATION.
            #
            # `sum(landed x idf)` rewards density of rare names, and the
            # densest place for rare names in any component is its import
            # block. On ha_core the true line ranked 225 of 332 behind
            # `from . import RainMachineConfigEntry, RainMachineData`.
            if seq[0] in ("import", "from", "class"):
                continue
            #: SORTED, AND THAT IS NOT TIDINESS.
            #:
            #: `w` below is a float sum over this list. `set` iteration order
            #: for strings depends on PYTHONHASHSEED, so the summands arrived
            #: in a different order on every run, the total differed in its
            #: last bit, and equal-scoring lines swapped places. Measured on a
            #: 125,719-line corpus with 1,000 landed tokens: three runs of the
            #: identical query returned three different orderings, and 17 of
            #: the top 900 rows moved. Nothing was wrong with any single run
            #: -- it just could not be reproduced, which makes every A/B
            #: comparison between configs noise at the margin.
            #:
            #: Sorting fixes the summation order. It also makes the Rust
            #: scorer's answer reachable: it sorts and dedups the line's
            #: tokens, so it was already computing the stable total.
            hit = sorted(t for t in set(seq) if t in landed)
            if len(hit) < min_hit:
                continue
            if heads is not None:
                g = self.gen_agree(seq, heads, look=gen_look)
                if g is not None and g < min_gen:
                    continue
            if min_frac > 0.0:
                # DOES THE LINE AS A WHOLE MATCH, OR DID ONE TOKEN LET IT IN?
                #
                # Admission is `t in landed` -- ANY single token. That is why
                # 84% of a scope becomes a candidate, and why `self.acquire()`
                # sits among 3,531 lines that also contain `self`: they all
                # carry identical evidence, so no weighting can order them.
                #
                # This asks a different question. Take the line, and its
                # neighbours when `ctx` says to, and measure what FRACTION of
                # its own weight the query reached. Punctuation and `#str`
                # weigh 0, so they neither help nor hurt; a long line with one
                # landed name scores low and is dropped, while `return false`
                # -- two tokens, both landed -- scores 1.0 and stays.
                lo = max(0, lid - ctx)
                hi = min(len(self.lines), lid + ctx + 1)
                cov = tot = 0.0
                for j in range(lo, hi):
                    f2, _l2, s2 = self.lines[j]
                    if f2 != fi:
                        continue
                    for t in s2:
                        w = tok_weight(t)
                        tot += w
                        if t in landed:
                            cov += w
                if tot > 0.0 and cov / tot < min_frac:
                    continue
            # Each token's contribution is CAPPED and the line is normalised by
            # its own length, so three rare names on a long line cannot beat
            # one on the line that matters.
            w = sum(landed[t] * min(self.idf(t), 6.0) * tok_weight(t)
                    for t in hit) / (1.0 + 0.06 * len(seq))
            #: THE LINKERS VOTE. See `link_relevance`.
            if LINK_W:
                w *= (1.0 + LINK_W * self.link_relevance(hit, landed))
            odd, why = self.oddity(seq)
            sc = w + 3.0 * odd
            if close > 0.0:
                # RATE THE LINE BY HOW CLOSE IT IS TO THE QUERY. NOTHING ELSE.
                #
                # `landed[t]` already IS closeness: 1.0 a word the user said,
                # 0.9 an identifier this repo builds from it, 0.7 through
                # WordNet, 0.5 arriving by containment, 0.055 the keyword
                # floor. It was being used as one factor inside
                # `landed x idf x tok_weight`, so corpus rarity and syntactic
                # class got a vote the query never asked them for.
                #
                # Here the query is the whole rating: the average closeness of
                # the line's own tokens. A line of floor tokens averages 0.055.
                # A line carrying a name the complaint reached averages near 1.
                # No boost, no frequency -- there was never a reason for either.
                num = den = 0.0
                for t in seq:
                    if tok_class(t) == "punct":
                        continue
                    den += 1.0
                    num += landed.get(t, 0.0)
                cl = (num / den) if den else 0.0
                sc = (1.0 - close) * sc + close * cl * 100.0
            if frac_w > 0.0:
                # COVERAGE AS A SIGNAL, NOT A GATE.
                #
                # As a filter, "admit only lines the query covers 50%" cut the
                # list 36% and lost 4 of 20 -- the same trade every filter here
                # makes, because a line like `self.acquire()` is covered 50% by
                # `self` alone and `return false` by the floor alone.
                #
                # But top-500 recall went UP while it did that, which no other
                # filter managed: the lines it drops really were outranking the
                # target. So keep every line -- presence is untouched by
                # construction -- and let coverage MULTIPLY the score instead.
                # A long line carrying one landed name is still a candidate; it
                # just stops beating a short line the query actually explains.
                cov = tot = 0.0
                for t in seq:
                    tw = tok_weight(t)
                    tot += tw
                    if t in landed:
                        cov += tw
                frac = (cov / tot) if tot > 0 else 0.0
                sc *= (1.0 - frac_w) + frac_w * frac
            if prefer is not None:
                # PATH PRIORITY. Multiplies, never admits or removes -- a file
                # that was not a candidate does not become one by being
                # preferred, and a candidate in an unpreferred file keeps its
                # place in the list at a lower depth. Presence cannot move.
                sc *= prefer.get(fi, 1.0)
            idx[lid] = (sc, w, odd, why, fi, li, len(hit))
            if boiler > 0.0:
                # COUNT AS WE GO. The words that are common IN THIS RESULT SET
                # are the ones that cannot tell its members apart -- and they
                # are known for free, from a Counter filled during the same
                # pass that builds the candidates. No second scan of the
                # corpus, no corpus-wide frequency table.
                for t in seq:
                    if tok_class(t) != "punct":
                        seen_here[t] += 1
        if boiler > 0.0 and idx:
            # A LINE MADE MOSTLY OF THIS RESULT SET'S OWN COMMON WORDS IS
            # BOILERPLATE. It cannot be the answer to a question the whole set
            # already shares an answer to.
            common = {t for t, _ in seen_here.most_common(boiler_n)}
            drop = []
            for lid in idx:
                seq = self.lines[lid][2]
                v = [t for t in seq if tok_class(t) != "punct"]
                if v and sum(1 for t in v if t in common) / len(v) >= boiler:
                    drop.append(lid)
            for lid in drop:
                del idx[lid]
        if func_p is not None and idx:
            # RANK THE FUNCTION, THEN ITS LINES.
            #
            # Scoring a line alone throws away the fact that its NEIGHBOURS
            # scored too. A wrong function can hold one line that happens to
            # carry two rare landed tokens; the right function usually holds
            # several lines that each carry some. Summing over the enclosing
            # def turns that spread-out agreement into one number.
            #
            # Divided by len**func_p, or the sum is just a vote for LENGTH: a
            # 200-line function outscores the correct 3-line one by having more
            # surface to match against. p=0.5 is the usual compromise between
            # summing (p=0, longest wins) and averaging (p=1, a 1-line function
            # with one lucky token wins). It is a default, not a finding.
            #
            # Ordering only. Nothing is dropped, so presence cannot move --
            # every line still in `idx` is still in the list, at a new depth.
            grp = {}
            for lid, v in idx.items():
                fi, li = v[4], v[5]
                fn = self.func_of(fi).get(li, "")
                # MODULE LEVEL IS NOT A FUNCTION.
                #
                # Keying it as one made every top-level line in a file share a
                # single group, so their scores summed into a total no real
                # function could reach: a module-level table of sensor
                # descriptions took the entire top of the list at p=0 and
                # p=0.5. There is no shared body to aggregate over -- these
                # lines are neighbours by accident of file, not by scope -- so
                # each stands alone and is ranked on its own score, exactly as
                # it is today.
                key = (fi, fn) if fn else ("~mod", fi, li)
                g = grp.setdefault(key, [0.0, 0, []])
                g[0] += v[0]
                g[1] += 1
                g[2].append(lid)
            rank = {}
            for key, (tot, cnt, lids) in grp.items():
                fs = tot / (cnt ** func_p) if cnt else 0.0
                #: CONTAINER COHERENCE, at the FUNCTION level -- which is where
                #: it belongs, because `compose` already decided that a
                #: function is the unit. `same_tok` matched by spelling alone,
                #: so the `index` in `Inventory` and the `index` in `Parser`
                #: were interchangeable; this asks whether the enclosing
                #: component's own vocabulary contains what the user said.
                #:
                #: ORDERING ONLY. Nothing is dropped, so presence cannot move --
                #: a wrong gate loses a case outright and a wrong bonus costs
                #: it rank.
                if COHERENCE_W and len(key) == 2 and landed:
                    fs *= (1.0 + COHERENCE_W
                           * self.coherence(key[0], lids and idx[lids[0]][5],
                                            landed))
                for lid in lids:
                    rank[lid] = fs
            best = sorted(
                idx.items(),
                key=lambda kv: (self.is_test(kv[1][4]),
                                -rank[kv[0]], -kv[1][0]))[:n]
        else:
            best = sorted(idx.items(),
                          key=lambda kv: (self.is_test(kv[1][4]),
                                          -kv[1][0]))[:n]
        self.last_pool = len(idx)
        return [(sc, w, odd, why, fi, li, nh) for _l, (sc, w, odd, why, fi, li, nh) in best]

    def use_vocab_linkers(self, root, hops=0, cap=400, verbose=True):
        """Rebuild `contains`/`container` at RESOLUTION level instead of
        BINDING level, from `vocab.py` sitting beside this file.

        OPT-IN. Nothing calls this; the web is unchanged until you do. Pair it
        with `c2e_web.LINK_W = 2.0` -- that combination is the one that was
        measured (top-10 6 -> 11 at hops=0; hops=1 was worse, 9).

            import c2e_web
            c2e_web.LINK_W = 2.0
            web.use_vocab_linkers(PROJECT_ROOT, hops=0)

        WHY IT MOVES ANYTHING. `declared_in` records `self` as a member of
        every method's container, so 344 components "contained" it and every
        name looked related to every other. Resolution level puts `self.foo`
        under the owning class and drops parameter-only bindings; `self` lands
        in 0 components and `dice` reaches exactly the words a dice actually
        touches.
        """
        import os as _os
        import sys as _sys
        _here = _os.path.dirname(_os.path.abspath(__file__))
        if _here not in _sys.path:
            _sys.path.insert(0, _here)
        import vocab as _vocab
        contains, container = _vocab.build(root, verbose=verbose,
                                           hops=hops, cap=cap)
        self.contains = contains
        self.container = container
        return self

    def link_relevance(self, hit, landed):
        """Is this token relevant IN CONTEXT, or did the name just collide?

        Admission is `t in landed` -- the token alone. So `__init__` is landed
        for every query that reaches any constructor, and every `__init__` in
        the project is admitted identically. The linkers know the difference:
        `Board.__init__` sits among board, pieces, players; `Tokenizer.__init__`
        among tokens, pos, source. Whichever neighbourhood the query is about
        is the real one.

        For each matched token, find the components that contain it and ask how
        much of THEIR vocabulary the query reached. Scores the token by its best
        neighbourhood.

        MULTIPLIES, NEVER ADMITS OR REMOVES -- a token whose linkers are
        irrelevant keeps its line in the pool, at a lower depth.
        """
        if not hit or not self.contains:
            return 0.0
        best = 0.0
        for t in hit:
            for c in (self.container.get(t) or ()):
                voc = self.contains.get(c) or ()
                if len(voc) < 2:
                    continue
                r = sum(1 for w in voc if w in landed) / len(voc)
                if r > best:
                    best = r
        return best

    def coherence(self, fi, li, want, cap_share=0.25):
        """Does THIS line's own container speak the user's words?

        `same_tok` matches by spelling, so the `index` in `Inventory` and the
        `index` in `Parser` satisfy a query identically. The linker knows the
        difference and was never asked.

        The first version asked whether the matched tokens were bound in a
        SHARED container, and it returned zero on every real run: `board` is
        bound in 5 containers and `piece` in 4, and they are not the same five.
        Names do not agree with each other -- they agree with a PLACE.

        So the question is asked from the candidate's own location instead. The
        line sits in some function; that function and its owner contain a set
        of names; how many of the user's words are in that set? A line inside
        `Parser` scores nothing for a query about boards, however many times it
        happens to spell `index`.

        A BONUS, NEVER A VETO -- a wrong gate loses the case outright, which is
        exactly what one bad `dirs` entry did today.
        """
        fn = self.func_of(fi).get(li, "")
        if not fn:
            return 0.0
        #: `func_of` gives a QNAME -- `Board._can_advance`. The last segment
        #: is the method, whose `contains` is only its own parameters; the
        #: OWNER is the class, and the class is the neighbourhood that matters.
        parts = [x.lower() for x in fn.split(".") if x]
        base = parts[-1]
        names = set()
        for seg in parts:
            names |= set(self.contains.get(seg, ()))
            if seg in self.contains:
                names.add(seg)
        n_cont = max(1, len(self.contains))
        for c in self.container.get(base, ()):
            if len(self.contains.get(c, ())) <= cap_share * n_cont * 4:
                names.add(c)
                names |= set(self.contains.get(c, ()))
        if not names:
            return 0.0
        hit = sum(1 for t in want if t in names)
        return hit / max(1, len(want))

    def select_seq(self, queries, want, only=None, n=5, max_lines=6,
                   cap=400000, min_frac=0.5, need=None):
        """ORDERED match against stored lines. The real selection.

        `select()` scored a BAG: how many distinct wanted words a run contains.
        A bag has no order, and a line is a sequence -- on ha_core that returned
        whatever was common and put the component nowhere. This takes the
        ordered queries the symptom implies and asks whether a run of real
        lines contains one of them IN ORDER, skipping freely between tokens.

        Punctuation weighs 0, so `(` and `:` shape the query without being able
        to satisfy it; keywords and one-letter names weigh 0.25, identifiers
        and operators 1.0. A run therefore cannot score by matching `if` and
        `:` alone -- which is exactly how `try : except : raise` matched 336
        windows on the stand-in corpus.
        """
        if not queries:
            return []
        # A query may end with `!tok` terms: tokens that must be ABSENT from
        # the run. They are not matched, they are a veto.
        qw = []
        for q in queries:
            pos = [t for t in q if not t.startswith("!")]
            neg = [t[1:] for t in q if t.startswith("!")]
            # AN OPERATOR IS EVIDENCE, NOT A REQUIREMENT.
            #
            # "put the arithmetic symbol unless especially stated -- look for
            # words." A complaint says "drops the first result"; it does not
            # say `<`. Counting the operator in the denominator meant a run
            # could be rejected for having the WRONG one -- which, for a
            # boundary or sign bug, is exactly the run we are looking for.
            #
            # So the bar is set by the WORDS, and a matching operator only adds
            # credit on top. `min_frac` therefore asks "do enough of the words
            # line up", and the symbol votes without ever vetoing.
            words = [t for t in pos if tok_class(t) != "op"]
            qw.append((pos, neg, sum(tok_weight(t) for t in words) or 1.0, q))

        def ordered(q, stream):
            """Weight of the longest ordered prefix of q present in stream."""
            best, ls = 0.0, len(stream)
            for st in range(ls):
                j, got = st, 0.0
                for t in q:
                    while j < ls and not same_tok(t, stream[j]):
                        j += 1
                    if j >= ls:
                        break
                    got += tok_weight(t)
                    j += 1
                if got > best:
                    best = got
            return best

        # Which lines are even worth reading?
        if only:
            lids = [i for i, (fi, _, _) in enumerate(self.lines) if fi in only]
        else:
            seen, lids = set(), []
            for t in sorted((w for w in want if w in self.lindex),
                            key=lambda w: len(self.lindex[w])):
                for lid in self.lindex[t]:
                    if lid not in seen:
                        seen.add(lid)
                        lids.append(lid)
                if len(lids) >= cap:
                    break
        out = []
        for lid in lids[:cap]:
            fi, li, seq = self.lines[lid]
            stream, j = list(seq), lid + 1
            while j < len(self.lines) and j - lid < max_lines:
                f2, _, s2 = self.lines[j]
                if f2 != fi:
                    break
                stream.extend(s2)
                j += 1
            sset = set(stream)
            # CHEAP TEST FIRST. `need` is a set intersection; `ordered()` is a
            # scan per query per window. Doing the veto first cut the run from
            # minutes to seconds -- the filter is not just for precision, it is
            # what makes the ordered match affordable at all.
            if need and not (need & sset):
                continue
            best_q, best_f = None, 0.0
            for pos, neg, tot, shown in qw:
                if neg and (set(neg) & sset):
                    continue                   # the token is there: not this bug
                f = min(1.0, ordered(pos, stream) / tot)
                if f > best_f:
                    best_q, best_f = shown, f
            if best_f < min_frac:
                continue                       # not this shape: leave it
            # SHAPE IS NOT ENOUGH, AND THIS IS WHY HALF THE CASES MISSED.
            #
            # `return false` matches hundreds of lines inside one component and
            # every one of them scores 100%. The true line was in that pile,
            # not above it. `need` is the discriminating vocabulary -- the
            # user's own rare words and the identifiers the named class
            # contains -- and a run must hold at least one of them. That turns
            # "every None guard in habitica" into "the None guards that also
            # mention something the user said".
            # A tie on shape is broken by the words the user actually gave.
            bonus = sum(want.get(t, 0.0) * tok_weight(t) * self.idf(t)
                        for t in set(stream) if t in want)
            #: CONTAINER COHERENCE. Off by default: COHERENCE_W is 0.0, so this
            #: file behaves exactly as it did unless a caller turns it on.
            if COHERENCE_W:
                bonus *= (1.0 + COHERENCE_W * self.coherence(fi, li, want))
            out.append((best_f, bonus, fi, li, best_q, j - lid))
        # A TEST IS NOT AN IMPLEMENTATION. `rainmachine` filled all five
        # slots with `tests/components/rainmachine/test_config_flow.py`, which
        # cannot contain the defect being described -- the complaint is about
        # runtime behaviour. Tests are not excluded (a repo may keep helpers
        # there) but they sort last, so they only appear once real source has
        # run out.
        def _is_test(fi):
            r = self.files[fi].replace(os.sep, "/").lower()
            return "/tests/" in r or "/test_" in r or r.endswith("/conftest.py")

        out.sort(key=lambda r: (_is_test(r[2]), -r[0], -r[1]))
        return out[:n]

    def select(self, want, n=5, ahead=6, min_new=2, max_lines=4, cap=60000):
        """WALK STORED LINES, WORD BY WORD. Nothing is chained, so nothing
        invented can come out: every candidate is a sequence that exists.

        The procedure as specified: seed on a wanted token, take the real line
        it sits in, read it word by word counting DISTINCT wanted words, then
        look at the next few lines -- if they keep supporting the query, keep
        going; if they stop, abandon and move to the next seed.

        `ahead` is how many following words must still say something. `min_new`
        is how many distinct wanted words a run must carry to be written at
        all -- one is a coincidence in a corpus this size.
        """
        seeds = sorted((t for t in want if t in self.lindex and is_word(t)),
                       key=lambda t: (len(self.lindex[t]), -want[t]))
        out, seen, budget = [], set(), cap
        for s in seeds:
            for lid in self.lindex[s]:
                if budget <= 0:
                    break
                budget -= 1
                fi, li, seq = self.lines[lid]
                if (fi, li) in seen:
                    continue
                seen.add((fi, li))
                hit, dry, run, weight = set(), 0, [], 0.0
                j = lid
                while j < len(self.lines) and len(run) < max_lines:
                    f2, l2, s2 = self.lines[j]
                    if f2 != fi:
                        break
                    fresh = False
                    for t in s2:                       # WORD BY WORD
                        if t in want and is_word(t) and t not in hit:
                            hit.add(t)
                            weight += want[t] * tok_weight(t) * self.idf(t)
                            fresh = True
                    run.append(s2)
                    dry = 0 if fresh else dry + len(s2)
                    if dry > ahead:                    # stopped supporting
                        run.pop()
                        break
                    j += 1
                if len(hit) >= min_new:
                    out.append((weight, len(hit), fi, li, run))
            if budget <= 0:
                break
        out.sort(key=lambda r: -r[0])
        return out[:n]

    def grow(self, want, start, max_len=12, lookahead=4, k=10, min_sup=1):
        """WALK THE STORED ADJACENCY. Extend while the next few tokens support
        the query; the moment they do not, abandon and return nothing.

        This is the procedure as described: the dictionary holds tokens next to
        each other as they really occur, so growing a line means asking "what
        does this corpus actually write after that", not searching a vocabulary.
        The support test looks AHEAD -- a token is accepted when it, or what
        follows it within `lookahead`, is something the query asked for. A
        branch that produces nothing wanted for `lookahead` steps is dropped
        rather than finished, which is what stops the walk wandering into
        `mime nonmultipart mimenonmultipart`.

        `want` maps token -> how much the query wanted it. Punctuation has
        weight 0 and is APPLIED, never chosen: it is emitted only because the
        corpus put it there, and it does not count as support.
        """
        line = [start]
        dry = 0
        # A WANTED TOKEN COUNTS ONCE. `=` is in most queries, and `self = self
        # = self` reset the abandon counter on every other step, so a branch
        # that had stopped saying anything new ran to full length. Support
        # means NEW support.
        used = {start} if want.get(start) else set()
        while len(line) < max_len:
            nxt = self.adj.get(line[-1])
            if not nxt:
                break
            best, best_sc = None, 0.0
            for tok, cnt in nxt.most_common(k):
                # does THIS token, or anything it leads to, support the query?
                here = 0.0 if tok in used else want.get(tok, 0.0) * tok_weight(tok)
                ahead = 0.0
                for t2, c2 in (self.adj.get(tok) or Counter()).most_common(4):
                    if t2 not in used:
                        ahead = max(ahead, want.get(t2, 0.0) * tok_weight(t2))
                # Frequency is a TIE-BREAK, not a reason. It used to be able to
                # outvote wanting, which is how the walk found the `self = self`
                # cycle: both ends are the corpus's most common successor.
                sc = here + 0.5 * ahead + 0.04 * math.log1p(cnt)
                if len(line) >= 2 and tok == line[-2]:
                    sc -= 1.0                    # no two-token cycles
                if sc > best_sc:
                    best, best_sc = tok, sc
            if best is None:
                break
            line.append(best)
            fresh = best not in used and want.get(best, 0.0) and is_word(best)
            if fresh:
                used.add(best)
            dry = 0 if fresh else dry + 1
            if dry > lookahead:
                return None                      # LEAVE IT, move to the next
        got = sum(1 for t in line if want.get(t, 0.0) and is_word(t))
        return line if got >= min_sup else None

    def generate(self, want, n=3, starts=12, **kw):
        """Seed on the rarest wanted tokens and grow a line from each."""
        seeds = sorted((t for t in want if t in self.adj and is_word(t)),
                       key=lambda t: (len(self.post.get(t, ())), -want[t]))
        out, seen = [], set()
        for s in seeds[:starts]:
            ln = self.grow(want, s, **kw)
            if not ln:
                continue
            key = tuple(ln)
            if key in seen:
                continue
            seen.add(key)
            sc = sum(want.get(t, 0.0) * tok_weight(t) * self.idf(t) for t in ln)
            out.append((sc, ln))
        out.sort(key=lambda r: -r[0])
        return out[:n]

def terms_for(case, sym, expanded):
    """Query terms: the symptom's own words plus the expander's, if supplied."""
    import hashlib
    t = set(c2e_terms._query_terms(sym))
    if expanded:
        k = hashlib.sha1(sym.strip().encode("utf-8")).hexdigest()[:12]
        got = expanded.get(k)
        if isinstance(got, dict):
            got = got.get("terms")
        for x in (got or []):
            t.add(str(x).lower())
    return t


_TALLY = []


def trace_case(web, c, style, root=".", run=6):
    """EVERY STEP, WITH THE TARGET LINE HELD UP AGAINST IT.

    This is the only place in the file that reads `file`/`line` before the
    output exists, and it exists to answer one question: at which stage does
    the pipeline stop being able to reach the buggy line? It prints, in order:

      0  is the dictionary even right -- is the target file indexed, are its
         lines stored, are its tokens in the vocabulary
      1  the user's English
      2  per word: does the component speak it, was it bridged, what did
         WordNet give back, what survived rule two
      3  the landed project tokens
      4  THE TARGET LINE's own tokens, and which of them the landing reached
      5  what the target line scored and what beat it

    If (4) is empty the seam never reached the code and nothing after it can
    work. If (4) is full and (5) is bad the landing is fine and the ranking is
    the problem. Those are different bugs and the log has never separated them.
    """
    sym = (c.get("symptoms", {}) or {}).get(style) or c.get("symptom") or ""
    tf = (c.get("file") or "").replace(os.sep, "/")
    tl = (c.get("line") or 0) - 1
    print("\n" + "#" * 74)
    print(f"# TRACE  {c.get('qname')}")
    print(f"# symptom: {sym}")
    print(f"# target : {tf}:{tl + 1}")
    print("#" * 74)

    # ---- 0. is the dictionary right --------------------------------------
    fi = next((i for i, f in enumerate(web.files)
               if os.path.relpath(f, root).replace(os.sep, "/") == tf), None)
    print("\n[0] DICTIONARY")
    if fi is None:
        print("    !! target file is NOT in the index -- nothing else matters")
        return
    print(f"    file indexed        : yes (#{fi})")
    tgt = [seq for f2, li, seq in web.lines if f2 == fi and li == tl]
    if not tgt:
        print(f"    !! no stored line at {tf}:{tl + 1} -- line numbering is off")
        nearby = [(li, seq) for f2, li, seq in web.lines
                  if f2 == fi and abs(li - tl) <= 2]
        for li, seq in nearby:
            print(f"       stored {li + 1}: {' '.join(seq)[:70]}")
        return
    seq = tgt[0]
    print(f"    line stored         : yes, {len(seq)} tokens")
    print(f"    tokens              : {' '.join(seq)[:100]}")
    miss = [t for t in seq if t not in web.vocab]
    print(f"    tokens NOT in vocab : {miss or '(none)'}")
    ids = [t for t in seq if tok_class(t) == "ident"]
    print(f"    identifiers         : {ids}")
    for t in ids[:6]:
        pcs = split_ident(t)
        back = [w for w in pcs if t in web.whole.get(w, ())]
        print(f"      {t:26s} pieces={pcs}  reachable from={back}")

    # ---- 1/2. english and the seam ---------------------------------------
    words = english_words(sym)
    only, named = web.scope_of(words, symptom=sym)
    inside = web.scope_idents(only) if only else set()
    print(f"\n[1] ENGLISH  {words}")
    print(f"    scope: {sorted(named) or '(none)'} -> {len(only)} files, "
          f"{len(inside)} identifiers inside")
    print(f"    target file in scope: {'yes' if fi in only else 'NO'}")
    print("\n[2] SEAM, WORD BY WORD")
    n_f = max(1, len(web.files))
    for w in words:
        here = w in inside
        df = len(web.post.get(w, ()))
        rare = df / n_f <= 0.01
        br = web.bridge(w, 8)
        kept = [b for b in br if (b in inside) if len(b) > 2]
        print(f"    {w:14s} in-scope={str(here):5s} df={df:<6d} rare={str(rare):5s} "
              f"wordnet={len(br):<3d} kept={kept[:6]}")

    # ---- 3/4. landing vs the target line ---------------------------------
    landed = web.land_english(words, only=only or None)
    print(f"\n[3] LANDED  {len(landed)} tokens")
    print(f"    {' '.join(sorted(landed, key=lambda t: -landed[t])[:24])}")
    reached = sorted(t for t in set(seq) if t in landed)      #: stable trace
    print(f"\n[4] TARGET LINE COVERAGE")
    print(f"    landed tokens present in the buggy line: {reached or '(NONE)'}")
    if not reached:
        print("    -> the seam never reached this line. Ranking is irrelevant.")
        need = [t for t in set(seq) if tok_class(t) == "ident"]
        print(f"    -> to reach it, landing would have had to produce one of: {need}")

    # ---- 5. scoring ------------------------------------------------------
    hits = web.compose(landed, only=only or None, n=10 ** 6, run=run, min_hit=1)
    at = next((k for k, h in enumerate(hits, 1) if h[4] == fi and h[5] == tl), 0)
    print(f"\n[5] RANK  {at or 'not a candidate'} of {len(hits)}")
    if at:
        sc, w, odd, why, _f, _l, nh = hits[at - 1]
        print(f"    target : score {sc:.1f} = weight {w:.1f} + 2 x oddity {odd:.1f}"
              f"  ({nh} landed tokens)")
    for sc, w, odd, why, f2, li, nh in hits[:3]:
        rel = os.path.relpath(web.files[f2], root).replace(os.sep, "/")
        print(f"    beat by: {rel}:{li + 1}  score {sc:.1f} "
              f"(weight {w:.1f}, oddity {odd:.1f}, {nh} tokens)")


#: Ordinary English that carries no information about code. Deliberately
#: short: the point of this design is that the USER'S WORDS reach the project
#: dictionary, so anything beyond function words gets to try.
_STOP = {
    "the", "a", "an", "of", "to", "in", "on", "at", "it", "its", "is", "are",
    "was", "were", "be", "been", "am", "i", "my", "me", "we", "our", "you",
    "your", "and", "or", "but", "if", "then", "than", "that", "this", "these",
    "those", "for", "from", "with", "without", "as", "so", "not", "no", "yes",
    "do", "does", "did", "doing", "have", "has", "had", "can", "could", "will",
    "would", "should", "shall", "may", "might", "must", "just", "even",
    "ever", "never", "always", "when", "what", "which", "who", "how", "why",
    "there", "here", "some", "any", "all", "every", "each", "very", "really",
    "like", "about", "into", "over", "after", "before", "up", "down", "out",
}


def english_words(symptom):
    """The user's own words, split as ENGLISH.

    `code2english._query_terms` is a code-oriented tokeniser and on a plain
    complaint it returned `email up,` -- two tokens, one of them punctuation,
    out of a thirteen-word sentence. Everything downstream depends on those
    words reaching the dictionary, so the split has to be a plain one and the
    stoplist has to be small.
    """
    return [w for w in re.findall(r"[a-z]+", (symptom or "").lower())
            if len(w) > 2 and w not in _STOP]


def improb_only(web, cases, style, n=5, root=".", score=False):
    """SCOPE BY NAME, THEN RANK BY IMPROBABILITY ALONE. No English at all.

    This has never been run, and the ha_core trace says it is the only thing
    left that can work. Seventeen of twenty target lines contained NOTHING the
    complaint could reach -- `except IndexError:`, `return False`,
    `if self._user_settings is None:` -- so lexical landing has no path to
    them by construction, and every fix to the RANKING of landed tokens moves
    a number that is already zero.

    What those lines do have is a shape the codebase disagrees with: `<=`
    where the repo writes `<`, `>= 2` where it writes `> 2`, a bare
    `except IndexError` where it writes one that re-raises. That is exactly
    what `oddity` measures, and it never reads the symptom -- so it cannot be
    defeated by a symptom whose words never appear in the code.

    The symptom is used for ONE thing: naming the component, which the trace
    shows already works (19 of 20 target files landed inside the scope).
    """
    print("\n" + "=" * 76)
    print("IMPROBABILITY ONLY  -- scope from the name, rank by disagreement")
    print("=" * 76)
    tally = []
    for c in cases:
        sym = (c.get("symptoms", {}) or {}).get(style) or c.get("symptom") or ""
        if not sym:
            continue
        words = english_words(sym)
        only, named = web.scope_of(words, symptom=sym)
        hits = web.improbable(only=only or None, n=n)

        verdict = ""
        if score and c.get("file") and c.get("line"):
            tf = c["file"].replace(os.sep, "/")
            tl = c["line"] - 1
            at = None
            for k, (_s, fi, li, _h) in enumerate(hits, 1):
                rel = os.path.relpath(web.files[fi], root).replace(os.sep, "/")
                if rel == tf and li == tl:
                    at = k
                    break
            verdict = (f"  ** CAUGHT ** (#{at} of {len(hits)})" if at else
                       f"  -- missed -- ({len(hits)} printed)")
            tally.append((c.get("qname") or tf, at))
            # THE CEILING, PRINTED BEFORE THE RANK.
            #
            # `improbable` only emits a line whose oddity is > 0, and `oddity`
            # only speaks when the corpus is lopsided enough (min_seen 8,
            # max_p 0.15). So there are two different failures and they need
            # different fixes: the target scored zero and can NEVER be printed
            # at any --top, or it scored and lost. Say which.
            tgt = [q for f2, l2, q in web.lines
                   if l2 == tl and os.path.relpath(
                       web.files[f2], root).replace(os.sep, "/") == tf]
            if tgt:
                osc, owhy = web.oddity(tgt[0])
                mark = "CANDIDATE" if osc > 0 else "NOT A CANDIDATE AT ANY TOP"
                extra = ", ".join(f"{t}->{u} ({pr:.0%})"
                                  for _i, t, pr, u in (owhy or [])[:2])
                verdict += f"\n    target oddity {osc:.1f}  {mark}  {extra}"
            else:
                verdict += "\n    target line NOT STORED -- indexing is off"

        print(f"\n  {sym}{verdict}")
        print(f"    scope: {' '.join(sorted(named)) or '(none)'} -> "
              f"{len(only) or len(web.files)} files")
        for sc, fi, li, why in hits:
            rel = os.path.relpath(web.files[fi], root).replace(os.sep, "/")
            note = ", ".join(f"{t}->{u} ({pr:.0%})" for _i, t, pr, u in why[:2])
            print(f"    --- {rel}:{li + 1}   oddity {sc:.1f}   {note}")
    if score and tally:
        print("\n" + "=" * 76)
        for name, at in tally:
            print(f"  {'CAUGHT' if at else 'missed':7s}  {name}"
                  + (f"   (#{at})" if at else ""))
        print(f"\n  CAUGHT {sum(1 for _, a in tally if a)}/{len(tally)}")


def _load_llm(path):
    """The model's reply, or None. A missing file is not an error: the run
    simply proceeds with the derived weights, exactly as it does today."""
    if not path:
        return None
    try:
        d = json.load(open(path, encoding="utf-8"))
        print(f"  llm re-weighting: {len(d)} case(s) from {path}")
        return d
    except Exception as e:                                    # noqa: BLE001
        print(f"  llm reply unreadable ({e}); derived weights only")
        return None


#: One row per case: how many LINES the pool holds and how many FUNCTIONS
#: those lines fall into. Written by `select_only` when --funcs is given.
_FUNCS = []


def rel_is_target(path, root, tf, li, tl):
    rel = os.path.relpath(path, root).replace(os.sep, "/")
    return rel == tf and li == tl


def select_only(web, cases, style, n=5, show=6, root=".", run=6,
                score=False, hop=0.0, hops=1, both=False,
                min_frac=0.0, ctx=0, frac_w=0.0,
                min_gen=0.0, gen_look=10, close=0.0,
                boiler=0.0, boiler_n=60, llm=None, llm_boost=3.0,
                func_p=None, dirs=None, prefer=None, prefer_w=3.0,
                dirs_map=None):
    """Plain English in; real lines of this repo out.

    THERE IS NO CODE TEMPLATE ANY MORE, and that removal is the point.

    The previous version carried a hand-written table of programming shapes --
    `if len ( ? ) < #num` and so on -- keyed on the seven bug kinds the eval
    generates. It could only ever find what it was written to find, it made
    WordNet decoration (the English never reached the code; the code came from
    the table), and no fixed set of shapes can cover arbitrary source.

    What runs now is the design as originally stated:

        the user's English
          -> WordNet widens it
          -> the PROJECT DICTIONARY keeps only what this repo speaks   (seam)
          -> the identifiers this repo BUILDS from those words
          -> the real lines carrying the most of them
          -> ranked also by how much each disagrees with its own codebase

    The component the user named scopes every step. `file`, `qname` and `line`
    are read only by `--score`, after the output exists.
    """
    print("\n" + "=" * 76)
    print("SELECTED RUNS  -- real lines, real locations, nothing invented")
    print("=" * 76)
    for c in cases:
        sym = (c.get("symptoms", {}) or {}).get(style) or c.get("symptom") or ""
        if not sym:
            continue
        words = english_words(sym)
        only, named = web.scope_of(words, symptom=sym)

        # ---- STAND-IN FOR THE MODEL'S PATH JUDGEMENT ----------------------
        #
        # The plan is to show an API model the DIRECTORIES a pool lives in and
        # let it say which could hold the bug. `--dirs` and `--prefer` are that
        # answer, supplied by hand, so the rest of the pipeline can be measured
        # before any model is wired in.
        #
        # THEY SEE PATH STRINGS AND NOTHING ELSE. No file is opened, no line is
        # read, no identifier is consulted. Whatever they do is exactly what a
        # model given only a directory listing could do -- which is the point:
        # if the answer only appears when the filter has seen the code, the
        # experiment has proved nothing about the model.
        # PER CASE, NOT PER RUN. A single global --dirs is wrong for
        # nineteen of twenty cases, which made it untestable on the only
        # kind of run we do. `--dirs-file` is {case: [dir, ...]} -- the same
        # shape as the --llm reply -- so each symptom gets its own answer,
        # exactly as a model would return one.
        ckey = c.get("qname") or c.get("file")
        cdirs = list(dirs or ())
        cpref = list(prefer or ())
        if dirs_map:
            e = dirs_map.get(ckey) or {}
            if isinstance(e, list):
                cdirs = cdirs + list(e)
            else:
                cdirs = cdirs + list(e.get("dirs", ()))
                cpref = cpref + list(e.get("prefer", ()))
        scope_note = ""
        if cdirs:
            keep = set()
            for fi, path in enumerate(web.files):
                rel = os.path.relpath(path, root).replace(os.sep, "/")
                if any(rel.startswith(d) for d in cdirs):
                    keep.add(fi)
            # INTERSECT, never replace. `--dirs` is a narrowing of the scope
            # the component already chose, so a directory outside that scope
            # cannot smuggle files back in.
            before = len(only) if only else len(web.files)
            only = (only & keep) if only else keep
            scope_note = (f"    --dirs       : {before} -> {len(only)} files"
                          f"   {' '.join(cdirs[:4])}")
        pmul = None
        if cpref:
            pmul = {}
            for fi, path in enumerate(web.files):
                rel = os.path.relpath(path, root).replace(os.sep, "/")
                if any(x in rel for x in cpref):
                    pmul[fi] = prefer_w
            scope_note += (f"\n    --prefer     : x{prefer_w} on "
                           f"{len(pmul)} files   {' '.join(cpref[:4])}")

        landed = web.land_english(words, only=only or None, hop=hop,
                                  hops=hops, both=both)
        if llm:
            # THE MODEL RE-WEIGHTS; IT NEVER ADMITS OR REMOVES.
            # Only names already in `landed`'s scope can be raised,
            # so a wrong or missing reply cannot cost presence.
            key = c.get('qname') or c.get('file')
            for nm in llm.get(key, ()):
                if nm in web.vocab:
                    landed[nm] = max(landed.get(nm, 0.0),
                                     min(1.0, llm_boost * 0.34))
        hits = web.compose(landed, only=only or None, n=n, run=run,
                           min_frac=min_frac, ctx=ctx, frac_w=frac_w,
                           func_p=func_p, prefer=pmul)
        if not hits:
            hits = web.compose(landed, only=only or None, n=n, run=run,
                               min_hit=1, min_frac=min_frac, ctx=ctx,
                               frac_w=frac_w, func_p=func_p, prefer=pmul)

        verdict = ""
        if score and c.get("file") and c.get("line"):
            tf = c["file"].replace(os.sep, "/")
            tl = c["line"] - 1
            at = None
            for k, (_s, _w, _o, _y, fi, li, _h) in enumerate(hits, 1):
                rel = os.path.relpath(web.files[fi], root).replace(os.sep, "/")
                if rel == tf and li == tl:
                    at = k
                    break
            # WAS IT ABSENT, OR PRESENT AND BURIED? Those are different bugs.
            #
            # `return false` is two keywords, both weighted 0.25 with idf ~1,
            # so it scores ~0.25 while any line carrying an identifier scores
            # 2-3.5 -- and every other `return False` in the component scores
            # EXACTLY the same, so they tie in a block far below the cut. The
            # log said "missed", which reads as "the seam never reached it".
            # It did reach it. Print the full pool and the true rank.
            full = web.compose(landed, only=only or None, n=10 ** 7, run=run,
                               min_hit=1, min_frac=min_frac, ctx=ctx,
                               frac_w=frac_w, func_p=func_p, prefer=pmul)
            deep = 0
            for k, (_s, _w, _o, _y, fi, li, _h) in enumerate(full, 1):
                rel = os.path.relpath(web.files[fi], root).replace(os.sep, "/")
                if rel == tf and li == tl:
                    deep = k
                    break
            if at:
                verdict = (f"  ** CAUGHT ** (printed #{at} of {len(hits)}; "
                           f"list is {len(full)})")
            elif deep:
                verdict = (f"  -- below the cut -- IN THE LIST at #{deep} of "
                           f"{len(full)}, but only {len(hits)} printed")
            else:
                verdict = (f"  -- ABSENT -- not a candidate at any depth "
                           f"({len(full)} scored)")
            _TALLY.append((c.get("qname") or tf, at, deep, len(full)))

            # HOW MANY FUNCTIONS IS THAT, REALLY?
            #
            # The list is counted in LINES, and a line is not a unit anyone
            # acts on -- 5,313 lines is unreadable, but the number of distinct
            # functions those lines fall into is a different number entirely,
            # and nobody has measured it. Every candidate line has an
            # enclosing def; collapsing the pool onto those names says what
            # the pool actually costs to look at. Counted here, from the same
            # `full` the rank came from, so the two numbers always agree.
            #
            # Module-level lines are counted apart. They have no enclosing
            # function, so folding them in would inflate the count with things
            # that are not functions at all.
            fseen, fmod, ftarget = {}, 0, None
            for _s2, _w2, _o2, _y2, fi2, li2, _h2 in full:
                fn = web.func_of(fi2).get(li2, "")
                if not fn:
                    fmod += 1
                    continue
                key = f"{os.path.relpath(web.files[fi2], root)}::{fn}"
                key = key.replace(os.sep, "/")
                fseen[key] = fseen.get(key, 0) + 1
                if ftarget is None and rel_is_target(
                        web.files[fi2], root, tf, li2, tl):
                    ftarget = key
            _FUNCS.append({
                "case": c.get("qname") or tf,
                "lines": len(full),
                "functions": len(fseen),
                "module_level_lines": fmod,
                "target_function": ftarget,
                "target_function_rank": (
                    1 + sorted(fseen, key=lambda k: -fseen[k]).index(ftarget)
                    if ftarget in fseen else None),
                "by_lines": sorted(fseen.items(), key=lambda kv: -kv[1]),
            })

        top = sorted(landed.items(), key=lambda kv: -kv[1])[:14]
        print(f"\n  {sym}{verdict}")
        print(f"    scope        : {' '.join(sorted(named)) or '(none named)'}"
              f"  -> {len(only) or len(web.files)} of {len(web.files)} files")
        # SAY SO, LOUDLY. A run where the flag silently did nothing looks
        # exactly like a run where the idea did not work, and one of those
        # already cost an afternoon.
        if scope_note:
            print(scope_note)
        print(f"    english      : {' '.join(words)}")
        print(f"    landed       : {' '.join(w for w, _ in top)}"
              f"   ({len(landed)} project tokens)")
        if not hits:
            print("    (nothing landed in this scope)")
        for sc, w, odd, why, fi, li, nh in hits:
            rel = os.path.relpath(web.files[fi], root).replace(os.sep, "/")
            note = ""
            if why:
                note = "  IMPROBABLE: " + ", ".join(
                    f"{t}->{u} ({pr:.0%})" for _i, t, pr, u in why[:2])
            print(f"    --- {rel}:{li + 1}   {nh} landed token(s), "
                  f"weight {w:.1f}{note}")
            try:
                src = _strip(open(web.files[fi], encoding="utf-8",
                                  errors="replace").read()).splitlines()
            except Exception:                                 # noqa: BLE001
                continue
            for ln in src[max(0, li - 1): li + 2]:
                if ln.strip():
                    print(f"        {ln.rstrip()[:96]}")
    if score and _TALLY:
        print("\n" + "=" * 76)
        print("SCORE  -- PRESENCE first, printing second. They differ.")
        print("=" * 76)
        for name, at, deep, pool in _TALLY:
            tag = "CAUGHT" if at else ("BURIED" if deep else "ABSENT")
            rank = at or deep or 0
            print(f"  {tag:7s}  {name}"
                  + (f"   (#{rank} of {pool})" if rank else
                     f"   (0 of {pool})"))
        got = sum(1 for _, at, _d, _p in _TALLY if at)
        pres = sum(1 for _, at, d, _p in _TALLY if at or d)
        pools = sorted(p for _, _, _, p in _TALLY)
        m = pools[len(pools) // 2] if pools else 0
        print(f"\n  PRESENT ANYWHERE IN THE LIST   {pres}/{len(_TALLY)}")
        print(f"  PRINTED WITHIN --top            {got}/{len(_TALLY)}")
        print(f"  LIST LENGTH  median {m:,}  min {pools[0]:,}  "
              f"max {pools[-1]:,}  total {sum(pools):,}")

        if _FUNCS:
            # THE SAME POOL, COUNTED IN FUNCTIONS.
            #
            # Not a filter and not a ranker -- the list is unchanged. This is
            # the measurement that has been missing: a pool of N lines is
            # really a pool of M functions, and until M is known there is no
            # way to say whether the function is a useful unit here or not.
            fn = sorted(f["functions"] for f in _FUNCS)
            ln = sum(f["lines"] for f in _FUNCS)
            fs = sum(f["functions"] for f in _FUNCS)
            md = sum(f["module_level_lines"] for f in _FUNCS)
            hit = sum(1 for f in _FUNCS if f["target_function"])
            print(f"\n  SAME POOL, COUNTED IN FUNCTIONS")
            print(f"    functions per case   median {fn[len(fn)//2]:,}  "
                  f"min {fn[0]:,}  max {fn[-1]:,}")
            print(f"    lines -> functions   {ln:,} -> {fs:,}  "
                  f"({ln / max(1, fs):.1f} lines per function)")
            print(f"    module-level lines   {md:,} of {ln:,} "
                  f"({100.0 * md / max(1, ln):.1f}%) -- no enclosing function")
            print(f"    target's function present in the pool  "
                  f"{hit}/{len(_FUNCS)}")
            for f in _FUNCS:
                r = f["target_function_rank"]
                print(f"      {str(f['case'])[:40]:42s} "
                      f"{f['lines']:8,} lines  {f['functions']:6,} funcs  "
                      + (f"target fn #{r} by line count"
                         if r else "target fn NOT in pool"))
            try:
                import json as _json
                os.makedirs("logs", exist_ok=True)
                with open("logs/funcs.json", "w", encoding="utf-8") as fh:
                    _json.dump(_FUNCS, fh, indent=1)
                print("    wrote logs/funcs.json "
                      "(every function in every pool, with its line count)")
            except Exception as e:                            # noqa: BLE001
                print(f"    (logs/funcs.json not written: {e})")


def generate_only(web, cases, style, expanded=None, run=8):
    """Print the runs of REAL source the web selected. No target, no score.

    Output first, metric second. This project spent a week believing numbers
    from a harness that fed the answer into the query, and the leak survived
    because everyone read the recall table and nobody read the input.
    """
    print("\n" + "=" * 74)
    print("SELECTED RUNS  (symptom -> real source the query supports)")
    print("=" * 74)
    for c in cases:
        sym = (c.get("symptoms", {}) or {}).get(style) or c.get("symptom") or ""
        if not sym:
            continue
        terms = terms_for(c, sym, expanded)
        landed = web.land(terms)
        print(f"\n  {sym}{verdict}")
        top = sorted(landed.items(), key=lambda kv: -kv[1])[:14]
        print(f"    landed : {' '.join(w for w, _ in top)}")
        hits = web.emit(landed, shape=None, terms=terms, run=run)
        if not hits:
            print("    (nothing supported)")
        for sc, nsup, fi, li, text in hits:
            rel = os.path.relpath(web.files[fi]).replace(os.sep, "/")
            print(f"    --- {rel}:{li + 1}   {nsup} distinct landed "
                  f"token(s), weight {sc:.2f}")
            for ln in text.splitlines()[:run]:
                if ln.strip():
                    print(f"        {ln.rstrip()[:96]}")


# =========================================================== EXPERIMENTS ===
def window_at(lines, i, half):
    return "\n".join(lines[max(0, i - half): i + half + 1])


def experiments(web, cases, root, style, rng, expanded=None, trials=40):
    """E2 and E3 in one pass: the same test at two granularities.

    Random windows are drawn from the SAME FILE, which controls for the
    component -- the one thing the existing gate already gets right. A win here
    has to come from locating the region, not the folder.
    """
    print(f"\n{'case':<34}{'fn hit':>8}{'fn rand':>9}{'fn x':>6}"
          f"{'ln hit':>8}{'ln rand':>9}{'ln x':>6}")
    fl, ll = [], []
    for c in cases:
        sym = (c.get("symptoms", {}) or {}).get(style) or c.get("symptom") or ""
        path = os.path.join(root, c["file"].replace("/", os.sep))
        if not sym or not os.path.isfile(path):
            continue
        lines = open(path, encoding="utf-8", errors="replace").read().splitlines()
        landed = web.land(terms_for(c, sym, expanded))
        if not landed or len(lines) < 30:
            continue
        ln = max(0, min(len(lines) - 1, int(c.get("line", 1)) - 1))

        def score(i, half):
            wt = set(line_tokens(window_at(lines, i, half)))
            return sum(v for t, v in landed.items() if t in wt)

        row = []
        for half, acc in ((20, fl), (2, ll)):
            true = score(ln, half)
            rand = [score(rng.randrange(len(lines)), half) for _ in range(trials)]
            m = sum(rand) / len(rand)
            lift = true / m if m else 0.0
            acc.append(lift)
            row += [true, m, lift]
        print(f"{c['qname'][:32]:<34}{row[0]:>8.2f}{row[1]:>9.2f}{row[2]:>5.1f}x"
              f"{row[3]:>8.2f}{row[4]:>9.2f}{row[5]:>5.1f}x")
    for name, acc in (("function-sized (+/-20 lines)", fl),
                      ("line-sized (+/-2 lines)", ll)):
        if acc:
            acc.sort()
            print(f"  {name:<30} median lift {acc[len(acc) // 2]:.2f}x   "
                  f"{sum(1 for x in acc if x > 1.5)}/{len(acc)} above 1.5x")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root")
    ap.add_argument("--cases", required=True)
    ap.add_argument("--style", default="vague")
    ap.add_argument("--limit-files", type=int, default=0)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--expanded", metavar="FILE",
                    help="JSON {sha1(symptom)[:12]: [term, ...]} from "
                         "llm_expand.py. WITHOUT THIS THE RAW SYMPTOM IS USED "
                         "and the query stage of the design is simply absent — "
                         "every number is then a floor, not a result.")
    ap.add_argument("--select", action="store_true",
                    help="walk STORED LINES word by word (the real mode)")
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--trace", type=int, default=-1,
                    help="dump every stage for one case index, "
                         "held up against its target line")
    ap.add_argument("--dirs", default="",
                    help="comma-separated path prefixes; only files under "
                         "them are candidates. Matched against the RELATIVE "
                         "PATH STRING only -- no file is opened. Intersected "
                         "with the component scope, never replacing it.")
    ap.add_argument("--prefer", default="",
                    help="comma-separated substrings; lines in matching paths "
                         "have their score multiplied by --prefer-w. Ordering "
                         "only: nothing is admitted or removed, so presence "
                         "cannot move.")
    ap.add_argument("--dirs-file", default="", dest="dirs_file",
                    help="JSON {case: [dir,...]} or "
                         "{case: {dirs:[...], prefer:[...]}} -- one answer "
                         "PER CASE, the shape a model would return. A global "
                         "--dirs is wrong for 19 of 20 cases; this is not.")
    ap.add_argument("--prefer-w", type=float, default=3.0, dest="prefer_w",
                    help="the multiplier --prefer applies (default 3.0)")
    ap.add_argument("--func", type=float, default=None, dest="func_p",
                    metavar="P",
                    help="rank by ENCLOSING FUNCTION first: a function scores "
                         "sum(its lines) / len**P, and its lines are printed "
                         "together, best function first. Ordering only -- "
                         "nothing is dropped, so presence cannot move. "
                         "Try 0.5. Omitted = today's per-line ordering.")
    ap.add_argument("--hop", type=float, default=0.0,
                    help="expand landed tokens one step through real "
                         "containment (class -> its methods and attributes), "
                         "at this weight. 0 disables.")
    ap.add_argument("--hops", type=int, default=1,
                    help="how many containment steps to take (with --hop)")
    ap.add_argument("--both", action="store_true",
                    help="hop upward as well as downward: a member reaches its "
                         "container and that container's other members")
    ap.add_argument("--frac", type=float, default=0.0, dest="min_frac",
                    help="admit a line only if this fraction of its own token "
                         "weight was reached by the query (0 = today's rule, "
                         "any single token admits)")
    ap.add_argument("--frac-w", type=float, default=0.0, dest="frac_w",
                    help="use coverage as a SCORE multiplier instead of a "
                         "gate: presence is untouched, a line the query only "
                         "grazes stops outranking one it explains. 0 = off.")
    ap.add_argument("--ctx", type=int, default=0,
                    help="measure --frac over the line plus this many lines "
                         "either side, not the line alone")
    ap.add_argument("--llm", default=None,
                    help="path to a .reply.json from c2e_llm.py: {case: "
                         "[names]}. Raises those names' landed weight. Never "
                         "admits or removes a line, so presence cannot fall.")
    ap.add_argument("--improb", action="store_true",
                    help="rank each scope by improbability alone, ignoring "
                         "the symptom's words entirely")
    ap.add_argument("--score", action="store_true",
                    help="label each case CAUGHT/missed AFTER selection, "
                         "using the case file's file+line. Read only for "
                         "scoring; the query never sees them.")
    ap.add_argument("--run", type=int, default=6,
                    help="how many consecutive lines a run may span "
                         "while it still supports the query")
    ap.add_argument("--no-cache", action="store_true",
                    help="rebuild even if a matching index exists")
    ap.add_argument("--generate", action="store_true",
                    help="print ONLY the generated lines — no scoring")
    a = ap.parse_args()

    rng = random.Random(a.seed)
    files = c2e_terms.source_files(a.root, skip_tests=True)
    if a.limit_files:
        files = files[:a.limit_files]
    print(f"corpus: {len(files)} file(s) under {a.root}", flush=True)
    print("  tokenising (NOT rendering — this is the source, broken up)",
          flush=True)
    # CACHE. Tokenising ha_core took 666 seconds and was thrown away at exit,
    # every run, including runs that changed nothing but a query. The key is
    # the corpus's own mtimes and sizes plus SCHEMA, so editing a file or the
    # tokeniser rebuilds and a rerun does not.
    # WHAT IS CACHED IS THE DICTIONARY, NOT THE TOKENISING.
    #
    # The first version stored `file -> its line tokens`, which is the cheap
    # half: `_strip` had already been made twenty times faster and skipping
    # co-occurrence had removed the quadratic part. The expensive half is
    # building the interlinked tables -- `lines`, `lindex`, `post`, `whole` --
    # over six million lines, and that was rebuilt and discarded every run.
    #
    # The signature is the CONTENT of every file, so the same twenty planted
    # edits from the same seed hit even though every mtime has changed.
    here = os.path.dirname(os.path.abspath(__file__))
    need_cooc = not a.select
    web, t0 = None, time.time()
    if not a.no_cache:
        probe = Web()
        probe.files = list(files)
        try:
            import hashlib as _h
            sigs = []
            for f in files:
                try:
                    raw = open(f, encoding="utf-8", errors="replace").read()
                except Exception:                             # noqa: BLE001
                    continue
                sigs.append(f"{f}|"
                            f"{_h.sha1(raw.encode('utf-8', 'replace')).hexdigest()[:16]}")
            sig = _h.sha1("\n".join(sigs).encode()).hexdigest()[:16]
            cache = os.path.join(here, f".c2e_dict_{SCHEMA}_{sig}.pkl")
            print(f"  corpus signature {sig} ({time.time() - t0:.0f}s to hash)")
            if os.path.exists(cache):
                t1 = time.time()
                web = Web.load(cache)
                print(f"  DICTIONARY cache HIT ({os.path.getsize(cache)/1e6:.0f}"
                      f" MB, {time.time() - t1:.0f}s) — no rebuild")
        except Exception as e:                                # noqa: BLE001
            print(f"  cache probe failed ({e}); building")
            web = None
    if web is None:
        if not need_cooc:
            print("  co-occurrence SKIPPED: --select walks stored lines and "
                  "never reads it")
        web = Web().build(files, cooc=need_cooc,
                          token_scope=need_cooc,
                          use_cache=not a.no_cache)
        if not a.no_cache and web.corpus_sig:
            cache = os.path.join(here, f".c2e_dict_{SCHEMA}_{web.corpus_sig}.pkl")
            try:
                web.save(cache)
                print(f"  dictionary cached: {os.path.getsize(cache)/1e6:.0f} MB")
            except Exception as e:                            # noqa: BLE001
                print(f"  dictionary not cached ({e})")

    cases = json.load(open(a.cases, encoding="utf-8"))
    expanded = None
    if a.expanded:
        try:
            expanded = json.load(open(a.expanded, encoding="utf-8"))
            print(f"  expansion: {len(expanded)} entr(ies) loaded")
        except Exception as e:                                # noqa: BLE001
            print(f"  expansion unreadable ({e}); RAW SYMPTOM ONLY")
    elif a.select:
        print("  expansion: english -> wordnet/morphology -> project "
              "dictionary — printed per case below")
    else:
        print("  expansion: NONE — raw symptom only, so this is a floor")
    if isinstance(cases, dict):
        cases = cases.get("cases", cases)
    if a.trace >= 0:
        for c in (cases if a.trace == 999 else [cases[a.trace]]):
            trace_case(web, c, a.style, root=a.root, run=a.run)
        return 0
    if a.improb:
        improb_only(web, cases, a.style, n=a.top, root=a.root, score=a.score)
        return 0
    if a.select:
        select_only(web, cases, a.style, n=a.top, root=a.root, run=a.run,
                    score=a.score, hop=a.hop, hops=a.hops, both=a.both,
                    min_frac=a.min_frac, ctx=a.ctx, frac_w=a.frac_w,
                    llm=_load_llm(a.llm), func_p=a.func_p,
                    dirs=[d.strip().replace("\\", "/")
                          for d in a.dirs.split(",") if d.strip()],
                    prefer=[x.strip().replace("\\", "/")
                            for x in a.prefer.split(",") if x.strip()],
                    prefer_w=a.prefer_w,
                    dirs_map=_load_llm(a.dirs_file) if a.dirs_file else None)
        return 0
    if a.generate:
        generate_only(web, cases, a.style, expanded)
        return 0
    experiments(web, cases, a.root, a.style, rng, expanded)
    return 0


if __name__ == "__main__":
    sys.exit(main())
