"""THE REPO'S OWN ENGLISH -- comments, docstrings, string literals.

`c2e_web` tokenises source and throws all three away: string literals are
normalised to `#str` (7,039 of them on L2D, all identical), and comments and
docstrings never enter the stream at all -- `ludo/main.py` starts at line 11,
so its module docstring, "the later slots are computer-controlled. Human
players roll with Space/click", is not in the index in any form.

That text is the ONLY place in a codebase written in the user's language
rather than the compiler's. A bug report says "humans and bots"; the code says
`is_human` and `ai`; the docstring says "computer-controlled ... Human
players". The bridge the report needs is already in the repository, and the
indexer deletes it before any bridging is attempted.

This builds it as a separate channel, keyed by function, so it can MULTIPLY a
candidate's score without touching admission -- presence cannot move.
"""
from __future__ import annotations

import ast
import io
import os
import re
import tokenize
from collections import Counter, defaultdict

WORD = re.compile(r"[A-Za-z][A-Za-z']{2,}")
STOP = set("""the and for that this with are was not you your from have has had
but all can any its it's their they them then than when what which who how why
one two use used using will would should could may might must into out off
over under more most some such only other same each per via etc set get make
made new old first last next both very just also about above below after
before here there where while does did done doing being been because""".split())


def _stem(w):
    for suf in ("ies", "es", "s", "ing", "ed", "ly"):
        if len(w) > 4 and w.endswith(suf):
            return w[: -len(suf)]
    return w


def words_of(text):
    out = []
    for m in WORD.finditer(text or ""):
        w = m.group(0).lower().replace("'", "")
        if len(w) >= 3 and w not in STOP:
            out.append(w)
    return out


def _scan_one(path):
    """One file -> {line: [words]} plus its module docstring words.

    TOP LEVEL and PICKLABLE for the same reason as `linker._parse_one`. It does
    NOT attribute lines to functions: that needs `web.func_of`, and the web is
    327 MB pickled for ha_core -- sending it to every worker would cost far
    more than the parsing saves. Attribution stays in the parent, where it is
    7 seconds.
    """
    try:
        src = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        return path, {}, []
    here = defaultdict(list)
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type in (tokenize.COMMENT, tokenize.STRING):
                here[tok.start[0] - 1].extend(words_of(tok.string))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pass
    modwords = []
    try:
        tree = ast.parse(src)
    except SyntaxError:
        tree = None
    if tree is not None:
        d = ast.get_docstring(tree)
        if d:
            modwords = words_of(d)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                 ast.ClassDef)):
                d = ast.get_docstring(node)
                if d:
                    here[node.lineno - 1].extend(words_of(d))
    return path, {k: v for k, v in here.items()}, modwords


def build_fast(web, root, workers=None, verbose=True, cache=True):
    """Same result as `build`, parsed in parallel and cached to disk."""
    import fastbuild
    paths = [p for fi, p in enumerate(web.files)
             if p.endswith(".py") and not web.is_test(fi)]

    def _do():
        return fastbuild.pmap(_scan_one, paths, workers=workers,
                              verbose=verbose, label="prose")

    rows = fastbuild.cached("prose", root, _do, verbose=verbose) if cache else _do()
    byp = {p: (h, m) for p, h, m in rows}
    per = defaultdict(Counter)
    for fi, path in enumerate(web.files):
        got = byp.get(path)
        if not got:
            continue
        here, modwords = got
        rel = os.path.relpath(path, root).replace(os.sep, "/")
        fmap = web.func_of(fi)
        names = set()
        for line, ws in here.items():
            fn = fmap.get(line, "")
            if fn:
                per[f"{rel}::{fn}"].update(_stem(w) for w in ws)
        for line, fn in fmap.items():
            if fn:
                names.add(f"{rel}::{fn}")
        if modwords:
            for k in names:
                for w in modwords:
                    per[k][_stem(w)] += 0.34
    idx = defaultdict(set)
    for k, c in per.items():
        for w in c:
            idx[w].add(k)
    return dict(per), dict(idx)


def build(web, root):
    """-> (per_func, word_index)

    per_func   "rel::name" -> Counter(stem -> times the prose says it)
    word_index stem -> {"rel::name"}

    Attribution is by LINE, through the same `func_of` the ranker uses, so a
    docstring belongs to the function it documents and a comment to the
    function it sits inside. Module-level prose is attributed to every
    function in the file at a discount -- a module docstring really is about
    all of them, and `ludo/main.py`'s is the case that proves it.
    """
    per = defaultdict(Counter)
    for fi, path in enumerate(web.files):
        if not path.endswith(".py") or web.is_test(fi):
            continue
        try:
            src = open(path, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        rel = os.path.relpath(path, root).replace(os.sep, "/")
        fmap = web.func_of(fi)
        here = defaultdict(list)          # line -> [words]
        # comments and string literals, with their real line numbers
        try:
            for tok in tokenize.generate_tokens(io.StringIO(src).readline):
                if tok.type in (tokenize.COMMENT, tokenize.STRING):
                    here[tok.start[0] - 1].extend(words_of(tok.string))
        except (tokenize.TokenError, IndentationError, SyntaxError):
            pass
        # docstrings, attributed to the thing they document
        try:
            tree = ast.parse(src)
        except SyntaxError:
            tree = None
        modwords = []
        if tree is not None:
            d = ast.get_docstring(tree)
            if d:
                modwords = words_of(d)
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                     ast.ClassDef)):
                    d = ast.get_docstring(node)
                    if d:
                        here[node.lineno - 1].extend(words_of(d))
        names = set()
        for line, ws in here.items():
            fn = fmap.get(line, "")
            if not fn:
                continue
            per[f"{rel}::{fn}"].update(_stem(w) for w in ws)
        for line, fn in fmap.items():
            if fn:
                names.add(f"{rel}::{fn}")
        # MODULE PROSE IS ABOUT THE WHOLE FILE, at a third of the weight.
        if modwords:
            for k in names:
                for w in modwords:
                    per[k][_stem(w)] += 0.34
    idx = defaultdict(set)
    for k, c in per.items():
        for w in c:
            idx[w].add(k)
    return dict(per), dict(idx)


def coverage(per, key, qstems):
    """What FRACTION of the report's words this function's prose speaks."""
    c = per.get(key)
    if not c or not qstems:
        return 0.0
    return sum(1 for s in qstems if c.get(s)) / len(qstems)
