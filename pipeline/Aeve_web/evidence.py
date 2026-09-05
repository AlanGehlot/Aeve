"""Cross-file evidence about a line, computed once per corpus, O(codebase).

THE GAP THIS FILLS. Everything upstream scores a line on its own: what it
matches, how its shape disagrees with the corpus's syntax habits. Two whole
classes of planted bug are invisible that way, and both are about what OTHER
lines say:

  * A VALUE in a data table. `'return_stmt': 'return'` is an ordinary line
    until you see that three sibling tables write `'return {value};'` under
    the same key. The map printed keys, so the bug was in the one place the
    map could not show.
  * A SIBLING FILE. Four scripts walk the same directory and differ in one
    literal. Retrieval put the right one at rank 1 and the model still picked
    its neighbour, because nothing on the page said what the neighbours
    write there.

Three kinds of evidence, each derived from the corpus and nothing else:

  entries   `LHS : RHS` / `LHS = RHS` segments, grouped by LHS across the
            whole corpus. For one segment: what do the other occurrences of
            the same key hold? (`twin` -> counts of every RHS seen)
  paths     a string literal that names a file or directory that exists in
            the repository: what is actually there (extensions, count).
  habits    the syntax statistics `oddity` already computes, printed as a
            sentence the reader can check (`= 0` here 55 of 71 times).

Nothing here names a language, a project, or a token. The segment splitter
knows `,` `:` `=` and brackets, which every data notation shares.
"""
from __future__ import annotations

import math
import os
import re
from collections import Counter, defaultdict

_TOK = re.compile(r"""
      (?P<str>"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*')
    | (?P<name>[A-Za-z_][A-Za-z0-9_]*)
    | (?P<num>0[xXoObB][0-9a-fA-F_]+|\d[\d_]*\.?[\d_]*(?:[eE][-+]?\d+)?)
    | (?P<op>[-+*/%<>!&|^~]=?|==|=|->|:=|::|\.)
    | (?P<punct>[()\[\]{}:,;])
""", re.X)

_OPEN, _CLOSE = "([{", ")]}"
_KEY_MAX = 4          # LHS at most this many tokens (`self.x`, `int str_len`)
_RHS_MAX = 80         # a longer RHS is a body, not a value


def _raw_tokens(text):
    return [(m.lastgroup, m.group()) for m in _TOK.finditer(text)]


def segments(text):
    """`[(lhs, rhs)]` for every `lhs: rhs` / `lhs = rhs` segment in one line.

    A line is split at commas that sit at the bracket depth the line opens
    with, so `{'_I': 'int', '_F': 'float'}` yields two segments and a call
    with keyword arguments yields one per argument. `==` is not `=`.
    """
    toks = _raw_tokens(text)
    if not toks:
        return []
    # strip one leading bracket run so a dict literal's own `{` does not
    # put every entry at depth 1
    depth, out, cur = 0, [], []
    base = None
    for kind, tok in toks:
        if tok in _OPEN:
            depth += 1
        if base is None and tok not in _OPEN:
            base = depth
        if tok == "," and depth == (base or 0):
            out.append(cur)
            cur = []
        else:
            cur.append((kind, tok))
        if tok in _CLOSE:
            depth -= 1
    out.append(cur)
    res = []
    for seg in out:
        seg = [(k, t) for k, t in seg if not (t in _OPEN + _CLOSE)]
        # first `:` or `=` at the segment's own level
        cut = None
        for i, (k, t) in enumerate(seg):
            if t in (":", "=") and 0 < i <= _KEY_MAX:
                cut = i
                break
            if t in (":", "=") :
                break
        if cut is None:
            continue
        lhs = seg[:cut]
        rhs = seg[cut + 1:]
        if not rhs or not lhs:
            continue
        if not any(k in ("name", "str") for k, _ in lhs):
            continue
        key = " ".join(t for _, t in lhs)
        val = " ".join(t for _, t in rhs).rstrip(" ,;")
        if len(val) > _RHS_MAX or not val:
            continue
        res.append((key, val))
    return res


def _valueish(rhs):
    """A VALUE, not a computation. `'return {value};'`, `0`, `depth + 1`,
    `True` -- something with a literal in it, short enough to be data. `json
    . load f` and `EvaluateAST root` are what the code does with data, and
    two functions doing different things with `data` is not a disagreement."""
    if len(rhs) > 60:
        return False
    return any(k in ("str", "num") for k, _ in _raw_tokens(rhs)) or \
        rhs.lower() in ("true", "false", "none", "null", "nil")


class Evidence:
    """Built once per corpus from `web.files`. Held per process."""

    def __init__(self, root, files, scope_of=None):
        """`scope_of(rel, line) -> str` names the function/binding a line
        belongs to. Two uses of a key in the SAME scope are one variable being
        updated, not siblings, so they never count as evidence about each
        other; without it every `x = x + 1` would be a "twin" of `x = 0`."""
        self.root = root
        self.files = list(files)
        self.rel = [os.path.relpath(f, root).replace(os.sep, "/") for f in self.files]
        self.scope_of = scope_of or self._default_scope
        #: key -> Counter(rhs) and key -> {rhs: [(rel, line, scope)]}
        self.twin: dict = defaultdict(Counter)
        self.where: dict = defaultdict(lambda: defaultdict(list))
        self.per_line: dict = {}          # (rel, line) -> [(key, rhs)]
        for rel, f in zip(self.rel, self.files):
            try:
                src = open(f, encoding="utf-8", errors="replace").read().splitlines()
            except OSError:
                continue
            seen_scope = set()
            for n, text in enumerate(src, 1):
                segs = [(k, v) for k, v in segments(text) if _valueish(v)]
                if not segs:
                    continue
                self.per_line[(rel, n)] = segs
                sc = self.scope_of(rel, n)
                for key, val in segs:
                    #: one vote per (key, scope): a loop that assigns `i`
                    #: three times is one habit, not three
                    if (key, sc, val) in seen_scope:
                        continue
                    seen_scope.add((key, sc, val))
                    self.twin[key][val] += 1
                    self.where[key][val].append((rel, n, sc))

    _fmaps: dict = {}

    def _default_scope(self, rel, line):
        """Line -> enclosing function/binding, from the polyglot func map
        (any tree-sitter language, module-level bindings included)."""
        fm = self._fmaps.get(rel)
        if fm is None:
            fm = {}
            try:
                import c2e_web
                path = os.path.join(self.root, rel)
                src = open(path, encoding="utf-8", errors="replace").read().splitlines()
                fm = c2e_web.polyglot_func_map(src, path) or {}
            except Exception:                                  # noqa: BLE001
                pass
            self._fmaps[rel] = fm
        return fm.get(line - 1, "")

    def _others(self, key, rel, line):
        """The key's uses OUTSIDE this line's own scope: Counter(rhs)."""
        sc = self.scope_of(rel, line)
        c = Counter()
        for v, occ in self.where[key].items():
            c[v] = sum(1 for r, n, s in occ if not (r == rel and s == sc))
        return +c

    # ------------------------------------------------------------ entries --
    def entry_surprise(self, rel, line, min_group=3, max_p=0.34, dominant=0.5):
        """[(key, rhs, p, usual, n)] for this line's segments whose value is a
        MINORITY among the corpus's other uses of the same key, where the
        corpus does have a habit (one value holds >= `dominant` of them)."""
        out = []
        for key, val in self.per_line.get((rel, line), ()):
            if key not in self.twin:
                continue
            c = self._others(key, rel, line)
            n = sum(c.values()) + 1           # + this line's own value
            if n < min_group:
                continue
            usual, un = c.most_common(1)[0]
            if usual == val or un / n < dominant:
                continue
            p = (c[val] + 1) / n
            if p <= max_p:
                out.append((key, val, p, usual, n))
        return out

    def entry_disagreement(self, rel, line):
        """How much do this line's siblings AGREE on something this line does
        not hold? For each segment: the share of the other occurrences that
        hold their most common value, when this line's value differs from it.
        Returns [(share, key, val, usual)], best first. Softer than
        `entry_surprise` -- no threshold -- and it is what orders the entries
        a map should show: siblings agreeing among themselves is the reader's
        signal, whether or not the majority clears a bar."""
        out = []
        for key, val in self.per_line.get((rel, line), ()):
            if key not in self.twin:
                continue
            c = self._others(key, rel, line)
            n = sum(c.values())
            if n < 2:
                continue
            usual, un = c.most_common(1)[0]
            if usual == val:
                continue
            out.append((un / n, key, val, usual))
        return sorted(out, reverse=True)

    def entry_context(self, rel, line, min_group=2):
        """What the OTHER occurrences of each key on this line hold -- the
        raw facts, for a reader; no threshold. [(key, rhs, [(other_rhs, n,
        [rels])])]"""
        out = []
        for key, val in self.per_line.get((rel, line), ()):
            if key not in self.twin:
                continue
            c = self._others(key, rel, line)
            if sum(c.values()) < min_group - 1:
                continue
            others = []
            for v, n in c.most_common(4):
                if v == val:
                    continue
                rels = sorted({r for r, _n, _s in self.where[key][v]})
                others.append((v, n, rels))
            if others:
                out.append((key, val, others))
        return out

    # --------------------------------------------------------------- paths --
    def path_facts(self, text, rel=None, max_ext=4):
        """For each string literal in `text` that names something that EXISTS
        under the repository root -- resolved from the root and from the
        file's own directory -- what is actually there. The filesystem is
        asked directly: data files and directories count too, since a script
        that walks a directory of `.grammar` files is looking at those, not
        at source."""
        out = []
        seen = set()
        for kind, tok in _raw_tokens(text):
            if kind != "str" or len(tok) < 4:
                continue
            lit = tok[1:-1].strip()
            if not lit or "{" in lit or " " in lit or lit in seen:
                continue
            #: A PATH, NOT A PATTERN. Regexes and separators also contain
            #: `/`; a path is identifier-ish segments joined by `/`, with
            #: no regex metacharacters, and not `.` or `..`.
            if lit.strip("./") == "" or not re.match(r"^[\w.\-/\\]+$", lit):
                continue
            seen.add(lit)
            cands = [lit]
            if rel:
                cands.append(os.path.join(os.path.dirname(rel), lit))
            for c in cands:
                p = os.path.normpath(os.path.join(self.root, c))
                if not p.startswith(os.path.normpath(self.root)):
                    continue
                if os.path.isdir(p):
                    try:
                        names = os.listdir(p)
                    except OSError:
                        break
                    ext = Counter((os.path.splitext(n)[1] or "(no ext)")
                                  for n in names if os.path.isfile(os.path.join(p, n)))
                    hist = ", ".join(f"{k} x{n}" for k, n in ext.most_common(max_ext))
                    out.append((lit, f"an existing directory with {len(names)} "
                                     f"entries: {hist}"))
                    break
                if os.path.isfile(p):
                    break                 # exists and is a file: unremarkable
            else:
                #: A PATH THAT DOES NOT EXIST is the remarkable case -- a
                #: wrong directory or extension is a bug shape of its own.
                if "/" in lit and not lit.startswith(("http", "\\")):
                    out.append((lit, "NOT found under the repository root"))
        return out

    # ---------------------------------------------------------------- uses --
    @staticmethod
    def uses_facts(web, rel, text, max_names=2, max_sites=3, max_df=8):
        """WHERE ELSE THE LINE'S RARE NAMES OCCUR -- `grep -rn name`, from the
        index the web already holds. For an identifier used in at most
        `max_df` lines of the corpus, the other sites (file:line) are the
        whole story of that name: where it is set, where it is read. A name
        used everywhere says nothing and is skipped."""
        import c2e_web
        out = []
        seen = set()
        for kind, tok in _raw_tokens(text):
            if kind != "name" or len(tok) <= 2:
                continue
            low = tok.lower()
            if low in seen or low in c2e_web.KEYWORD:
                continue
            seen.add(low)
            sites = web.post.get(low) or ()
            if not (2 <= len(sites) <= max_df):
                continue
            here = [(fi, li) for fi, li in sites
                    if os.path.relpath(web.files[fi], web_root(web)).replace(os.sep, "/") == rel]
            others = []
            for fi, li in sites:
                r = os.path.relpath(web.files[fi], web_root(web)).replace(os.sep, "/")
                others.append(f"{os.path.basename(r)}:{li + 1}")
            if others:
                out.append(f"`{tok}` also at " + ", ".join(others[:max_sites]) +
                           (f" (+{len(others) - max_sites})" if len(others) > max_sites else ""))
            if len(out) >= max_names:
                break
        return out

    # -------------------------------------------------------------- habits --
    @staticmethod
    def habit_facts(web, seq, strong=False):
        """`oddity_parts` hits as sentences: what the corpus writes here.

        `strong` keeps only the surprises worth a SELECTIVE stage's
        attention: a literal where the corpus overwhelmingly writes another
        (p <= 0.1, usual >= 75%), or an operator swapped for one of its own
        family (`<=` for `<`, `+` for `-`). A `->` "where the corpus writes
        `or`" is a bigram-context artefact, not a swap, and is dropped."""
        import c2e_web
        out = []
        try:
            _parts, hits = web.oddity_parts(seq)
        except Exception:                                      # noqa: BLE001
            return out
        fam = getattr(c2e_web, "_FAMILY", {})
        for pos, tok, p, usual in hits:
            if strong:
                is_num = isinstance(seq[pos], c2e_web.NumTok)
                if is_num:
                    #: NOT FOR THE MAP. A bigram slot is too coarse to make a
                    #: literal a file-level fact: `return 2` is "surprising"
                    #: because most returns are `return 0`, and every file has
                    #: a few of those. The value channel stays in pass 2,
                    #: under the line, where the reader can weigh it.
                    continue
                elif tok == "(nothing)" or usual == "(nothing)":
                    continue
                elif fam.get(str(tok)) is None or fam.get(str(tok)) != fam.get(str(usual)):
                    continue
            l = str(seq[pos - 1]) if pos > 0 else "^"
            r = str(seq[pos + 1]) if pos + 1 < len(seq) else "$"
            if tok == "(nothing)":
                out.append(f"between `{l}` and `{r}` this repo writes `{usual}` "
                           f"{100 - int(p * 100)}% of the time; here nothing")
            else:
                out.append(f"`{tok}` between `{l}` and `{r}`: this repo writes "
                           f"`{usual}` there {100 - int(p * 100)}% of the time")
        return out


def web_root(web):
    """The corpus root the web was built over, recovered from its files."""
    r = getattr(web, "_root", None)
    if r is None:
        r = os.path.commonpath(web.files) if web.files else ""
        if os.path.isfile(r):
            r = os.path.dirname(r)
        web._root = r
    return r


_CACHE = {}


def get(root, files, web=None):
    key = (os.path.abspath(root), len(files))
    ev = _CACHE.get(key)
    if ev is None:
        scope_of = None
        if web is not None:
            rel_fi = {os.path.relpath(f, root).replace(os.sep, "/"): i
                      for i, f in enumerate(web.files)}

            def scope_of(rel, line):
                fi = rel_fi.get(rel)
                return web.func_of(fi).get(line - 1, "") if fi is not None else ""
        ev = Evidence(root, files, scope_of)
        _CACHE[key] = ev
    return ev


def annotate(root, web, rel, lines, max_notes=6, strong_only=False):
    """`{line_no: "note"}` for the source lines of one shown candidate.

    `lines` is `[(line_no, text)]` as `hybrid.func_source` returns it. Notes
    are facts, phrased so the reader can verify them; the reader decides what
    they mean. Capped so a hundred-entry table does not become a hundred
    footnotes -- surprises first, then plain context.
    """
    ev = get(root, web.files, web)
    fi = next((i for i, r in enumerate(ev.rel) if r == rel), None)
    seqs = {}
    if fi is not None:
        for f2, li, seq in web.lines:
            if f2 == fi:
                seqs[li + 1] = seq
    notes, plain = {}, {}
    for ln, text in lines:
        parts = []
        es = ev.entry_surprise(rel, ln, min_group=4 if strong_only else 3,
                               dominant=0.75 if strong_only else 0.5)
        for key, val, p, usual, n in es:
            parts.append(f"{key} is {usual} in {n - ev.twin[key][val]} of "
                         f"{n} places this key appears in the repo")
        for lit, what in ev.path_facts(text, rel):
            parts.append(f"{lit!r} is {what}")
        if fi is not None and ln in seqs:
            parts.extend(ev.habit_facts(web, seqs[ln], strong=strong_only))
        if parts and not strong_only:
            parts.extend(ev.uses_facts(web, rel, text))
        if parts:
            notes[ln] = "; ".join(parts)
            continue
        ctx = ev.entry_context(rel, ln)
        if ctx:
            key, val, others = ctx[0]
            o = "; ".join(f"{v} in {', '.join(os.path.basename(r) for r in rels[:3])}"
                          for v, n, rels in others[:2])
            plain[ln] = f"elsewhere {key} is {o}"
    keep = dict(list(notes.items())[:max_notes])
    if strong_only:
        #: only the surprises -- a value against a dominant sibling habit, a
        #: literal against the corpus's habit, a path that does not exist.
        #: This is what a SELECTIVE stage (the map) gets to see.
        return keep
    for ln, s in plain.items():
        if len(keep) >= max_notes:
            break
        keep[ln] = s
    return keep
