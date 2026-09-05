"""linker -- every symbol in a project, and every edge between them.

WHY THIS EXISTS. `c2e_web.declared_in` answers "where is this name written",
which is BINDING level and wrong twice: a method's receiver parameter appears
to be a member of every container; and a class's real vocabulary is what it
TALKS ABOUT -- its methods, the attributes it sets, the types it constructs,
the functions it calls -- none of which is "bound in the class body".
`vocab.py` fixed the first. This fixes the rest, and adds the edges the ranker
needs to ask context questions instead of spelling questions.

WHY IT WAS REWRITTEN. The first version was `import ast`, and `build()` walked
`fastbuild.py_files` -- a `*.py` glob. On a 1450-file TypeScript corpus it
walked ZERO files and returned an empty Linker without raising, so
`contains`/`container` were empty, and `hop_contains`, `cohere`,
`link_relevance`, `coherence`, `LINK_W`, `ctx_w` and `gate_defs` were all
silently no-ops. Half the ranker was off on every project that was not Python,
and nothing said so. It is a parse tree now, from `tsgraph`, for every grammar
the language pack ships.

WHAT IS A SYMBOL
    module    a file
    class     a class, struct, trait, interface, enum -- whatever the grammar
              calls the thing that owns methods
    function  a top-level definition
    method    a definition inside a class
    var       a bound name
    attr      a receiver-qualified assignment, owned by the enclosing class
    alias     an imported name

WHAT IS AN EDGE
    contains    scope -> the symbols defined inside it
    uses        scope -> every name it reads
    calls       scope -> what it calls
    inherits    class -> its bases
    typeof      var/param -> the type it is annotated as or constructed from
    imports     module -> (module, name)
    attr_of     attribute -> its owning class

NOTHING BELOW NAMES A NODE KIND OF ANY LANGUAGE. Two grammar-derived inputs
do all the work:

  KINDS -- `tsgraph.kinds_for(lang)` reads the grammar's own list of node kinds
  and sorts them into functions and classes by their English stems. Already
  measured across 35 languages; this module reuses it rather than inventing a
  second opinion.

  FIELDS -- tree-sitter grammars label a node's children (`name`, `body`,
  `left`, `value`, `function`, `object`, `type`, `declarator`). Field names are
  a tree-sitter convention and are far steadier across grammars than kind
  names, so the walk asks a node what ROLE each child plays rather than what
  the grammar happens to call it. A grammar that labels nothing still yields
  scopes and uses -- it just contributes fewer edges, which is degradation,
  not breakage.

RESOLUTION WITHOUT A TYPE CHECKER. The same four rules, restated structurally:

  1  A receiver-qualified write belongs to the enclosing class. The receiver
     is not a word this file knows: it is either the enclosing method's FIRST
     PARAMETER (`self`, `this` where it is declared) or a node the grammar
     marks as a keyword rather than an identifier (`this` where it is not).
     Both are shapes, not spellings, so the rule holds in every language.
  2  `b = Board(...)` then `b.move()` -- one local binding, no dataflow.
  3  A `type` field states the type outright.
  4  An import states the module a name came from.
"""
from __future__ import annotations

import os
from collections import defaultdict

#: Never vocabulary: they are grammar, not subject matter. Single letters and
#: the conventional receivers, which are the only words a linker must know are
#: not about anything.
NOISE = {"self", "cls", "this", "me", "args", "kwargs", "_", "__", "e", "ex",
         "i", "j", "k", "n", "x", "y", "v", "s", "t", "f"}

#: FIELD ROLES. The vocabulary is tree-sitter's, not a language's, and every
#: lookup is a miss-tolerant `child_by_field_name` -- a grammar that does not
#: use a role simply never matches it.
_F_NAME = ("name", "alias", "declarator", "pattern")
_F_BIND = ("left", "pattern", "declarator", "target", "variable")
_F_VALUE = ("value", "right", "default_value", "initializer")
_F_TYPE = ("type", "return_type", "annotation", "parameter_type")
_F_RECV = ("object", "receiver", "operand", "argument", "value", "left")
_F_PROP = ("property", "field", "name", "attribute", "right")

#: Kind STEMS, matched against the grammar's own kind names the same way
#: `tsgraph.kinds_for` does. Every one is an English word that names a
#: construct, not a node type any particular language defines.
_W_CALL = ("call", "invocation", "new_expression", "construct")
_W_IMPORT = ("import", "use_declaration", "require", "include", "using")
_W_MEMBER = ("member", "attribute", "field_expression", "field_access",
             "selector", "property_access", "qualified", "scoped_identifier",
             "navigation", "subscript_expression", "access_expression")
_W_ASSIGN = ("assignment", "declarator", "declaration", "binding",
             "let_declaration", "variable", "parameter", "pattern")
_W_INHERIT = ("superclass", "extends", "base_class", "heritage", "implements",
              "trait_bounds", "class_heritage", "argument_list")


class Scope:
    __slots__ = ("kind", "name", "qname", "file", "line", "parent",
                 "defines", "uses", "calls", "bases", "types", "attrs")

    def __init__(self, kind, name, qname, file, line, parent):
        self.kind, self.name, self.qname = kind, name, qname
        self.file, self.line, self.parent = file, line, parent
        self.defines = set()      # names bound here (not parameters)
        self.uses = set()         # names read here
        self.calls = set()        # names called here
        self.bases = set()        # class bases
        self.types = {}           # local name -> type name (rules 2 and 3)
        self.attrs = set()        # receiver-qualified writes

    def __repr__(self):
        return f"<{self.kind} {self.qname}>"


# --------------------------------------------------------------- shapes --
def _is_ident(node):
    """A leaf the grammar calls a name. Shape first: a NAMED node with no
    children is a token, and the kinds that carry identifiers all say so in
    their name. Enumerating them per grammar is what this module exists to
    stop doing."""
    if node is None or not node.is_named or node.child_count:
        return False
    t = node.type
    #: `instance_variable` (Ruby's `@bucket`, PHP's `$this->x`, Perl's `$x`)
    #: is a name the grammar spells with a sigil. Dropping it lost every
    #: attribute in those languages -- which is most of what a class IS.
    return ("identifier" in t or "name" in t or "variable" in t or
            t in ("constant", "word", "symbol", "label"))


def _word(text):
    """The identifier inside a token that may carry a sigil (`@x`, `$x`, `&x`)
    or a suffix (`x?`, `x!`). Returns "" if there is no identifier in it."""
    w = str(text).strip().lstrip("@$&*%:").rstrip("?!")
    return w if w and (w[0].isalpha() or w[0] == "_") and \
        all(c.isalnum() or c == "_" for c in w) else ""


def _txt(node, src):
    if node is None:
        return ""
    return src[node.start_byte:node.end_byte].decode("utf-8", "replace")


def _kind_is(node, words):
    t = node.type.lower()
    return any(w in t for w in words)


def _field(node, names):
    for f in names:
        ch = node.child_by_field_name(f)
        if ch is not None:
            return ch
    return None


def _idents_under(node, src, cap=64):
    """Every identifier leaf in a subtree. Used for the binding side of an
    assignment, where the target may be a tuple, an array pattern, an object
    destructuring, or a declarator wrapping a declarator."""
    #: DOCUMENT ORDER, NOT STACK ORDER. A LIFO walk returns a subtree's names
    #: backwards, and two callers depend on the order: a receiver's TYPE is
    #: its last identifier (`(q *Queue)`) and a declaration's NAME is its
    #: first. Reversed, every Go method was filed under its receiver variable
    #: -- `c.go::q::Push` instead of `c.go::Queue::Push`.
    out, stack = [], list(node.children) if not _is_ident(node) else [node]
    while stack and len(out) < cap:
        n = stack.pop(0)
        if _is_ident(n):
            t = _word(_txt(n, src))
            if t:
                out.append(t)
        else:
            stack[:0] = list(n.children)
    return out


def _last_name(node, src):
    """The name a call or a qualified reference actually invokes: the LAST
    identifier of `a.b.c()` is `c`, which is the name the project defines."""
    ids = []
    stack = [node]
    while stack:
        n = stack.pop(0)
        if _is_ident(n):
            ids.append(_word(_txt(n, src)))
        elif _kind_is(n, _W_MEMBER) or n.type.endswith(("expression", "reference")):
            stack = list(n.children) + stack
    ids = [i for i in ids if i]
    return ids[-1] if ids else ""


def _first_param(node, src):
    """The declared receiver of a method, where the language declares one.

    Python and Rust write it (`self`); JavaScript, Java and C# do not and use
    a keyword instead. Asking for the first parameter covers the first group
    and returns nothing for the second, which is exactly right -- the keyword
    case is caught by `_is_ident` failing on a keyword node.
    """
    ps = node.child_by_field_name("parameters") or \
        node.child_by_field_name("parameter_list")
    if ps is None:
        for ch in node.children:
            if "parameter" in ch.type:
                ps = ch
                break
    if ps is None:
        return ""
    for ch in ps.named_children:
        ids = _idents_under(ch, src, cap=1)
        return ids[0] if ids else ""
    return ""


# ----------------------------------------------------------------- walk --
class _Walk:
    """One pass per file. The scope stack is the whole trick: a name's owner is
    whatever scope is open when it is bound."""

    def __init__(self, rel, src, func_kinds, class_kinds, out):
        self.rel, self.src, self.out = rel, src, out
        self.fk, self.ck = func_kinds, class_kinds
        mod_name = rel.rsplit("/", 1)[-1]
        mod_name = mod_name.rsplit(".", 1)[0] if "." in mod_name else mod_name
        mod = Scope("module", mod_name, rel, rel, 0, None)
        out[rel] = mod
        self.stack = [mod]
        self.recv = [""]          # the receiver word of each open scope
        self.spans = [-1]         # the start byte of each open scope

    @property
    def cur(self):
        return self.stack[-1]

    def cls_scope(self):
        for s in reversed(self.stack):
            if s.kind == "class":
                return s
        return None

    def _push(self, kind, name, line, owner=""):
        parent = self.cur
        if owner:
            #: A RECEIVER NAMES THE OWNER EVEN WHEN THE OWNER IS NOT OPEN.
            #: Go and Rust write methods outside the type's body, so the scope
            #: stack cannot know the class -- the receiver does. The owning
            #: scope is created if this file has not defined it yet, because a
            #: type declared in one file and extended in another is normal.
            oq = f"{self.rel}::{owner}"
            oc = self.out.get(oq)
            if oc is None:
                oc = Scope("class", owner, oq, self.rel, line, self.stack[0])
                self.out[oq] = oc
            parent = oc
        qname = f"{parent.qname}::{name}" if parent.kind != "module" \
            else f"{self.rel}::{name}"
        #: A grammar can produce two definitions of the same name in one
        #: scope (an overload, a declaration plus its definition). Merging
        #: them is right: they are one symbol to a ranker.
        s = self.out.get(qname)
        if s is None:
            s = Scope(kind, name, qname, self.rel, line, parent)
            self.out[qname] = s
        parent.defines.add(name)
        self.stack.append(s)
        return s

    # -- the visit ---------------------------------------------------------
    def walk(self, node):
        t = node.type
        src = self.src
        pushed = False

        if t in self.fk or t in self.ck:
            name = _tsname(node, src)
            #: ONE CONSTRUCT, TWO KINDS. A grammar can wrap a definition in a
            #: kind that is also in the set -- TypeScript's `class_declaration`
            #: holds a `class`, Ruby's `class` holds a `class`. Both start at
            #: the same byte, and pushing twice produced `Renderer::Renderer`,
            #: a phantom class that owns the real one's methods. The span is
            #: the identity of a definition, not the kind name.
            if name and self.stack[-1].kind != "module" and \
                    node.start_byte == self.spans[-1]:
                name = ""
            if name:
                is_cls = t in self.ck
                owner = "" if is_cls else _receiver_type(node, src)
                kind = "class" if is_cls else (
                    "method" if (self.cur.kind == "class" or owner)
                    else "function")
                s = self._push(kind, name, node.start_point[0] + 1,
                               owner=owner)
                pushed = True
                self.spans.append(node.start_byte)
                self.recv.append("" if is_cls else _first_param(node, src))
                if is_cls:
                    for ch in node.children:
                        if _kind_is(ch, _W_INHERIT):
                            for b in _idents_under(ch, src, cap=8):
                                s.bases.add(b)
                                s.uses.add(b)
                else:
                    #: A PARAMETER IS NOT VOCABULARY. It is the caller's word,
                    #: not this function's subject -- and a receiver counted as
                    #: a member of every container is what made everything look
                    #: related to everything.
                    ps = node.child_by_field_name("parameters") or \
                        node.child_by_field_name("parameter_list")
                    if ps is not None:
                        for p in ps.named_children:
                            for w in _idents_under(p, src, cap=4):
                                if w not in NOISE and w != self.recv[-1]:
                                    s.uses.add(w)
                            ty = _field(p, _F_TYPE)
                            if ty is not None:
                                for w in _idents_under(ty, src, cap=4):
                                    s.uses.add(w)
                                nm = _idents_under(p, src, cap=1)
                                tn = _idents_under(ty, src, cap=1)
                                if nm and tn:
                                    s.types[nm[0]] = tn[0]      # rule 3
                    rt = _field(node, ("return_type",))
                    if rt is not None:
                        for w in _idents_under(rt, src, cap=4):
                            s.uses.add(w)

        elif _kind_is(node, _W_IMPORT):
            #: RULE 4. The import states where a name came from, so a call on
            #: it is not ambiguous with every same-named definition elsewhere.
            for w in _idents_under(node, src, cap=32):
                self.cur.defines.add(w)

        elif _kind_is(node, _W_CALL):
            fn = node.child_by_field_name("function") or \
                node.child_by_field_name("constructor") or \
                (node.named_children[0] if node.named_children else None)
            nm = _last_name(fn, src) if fn is not None else ""
            if nm and nm not in NOISE:
                self.cur.calls.add(nm)
                self.cur.uses.add(nm)
                #: RULES 2 AND 3 PAYING OFF: a call on a name whose type is
                #: known resolves to that type's member, not to every
                #: same-named member in the project.
                if fn is not None and _kind_is(fn, _W_MEMBER):
                    r = _field(fn, _F_RECV)
                    rn = _txt(r, src) if _is_ident(r) else ""
                    owner = self.cur.types.get(rn)
                    if owner:
                        self.cur.calls.add(f"{owner}.{nm}")

        elif _kind_is(node, _W_ASSIGN):
            tgt = _field(node, _F_BIND)
            val = _field(node, _F_VALUE)
            if tgt is None and val is not None and node.named_children:
                tgt = node.named_children[0]
            if tgt is not None:
                if _kind_is(tgt, _W_MEMBER):
                    self._member_write(tgt)
                elif "instance" in tgt.type or "property" in tgt.type:
                    #: RULE 1 WITHOUT A RECEIVER EXPRESSION. Ruby's `@bucket`,
                    #: PHP's and Perl's sigilled members are receiver-qualified
                    #: in the SPELLING, not in the tree -- the grammar says so
                    #: by calling the node an instance variable.
                    c = self.cls_scope()
                    for w in _idents_under(tgt, src, cap=4):
                        if c is not None:
                            c.attrs.add(w); c.defines.add(w)
                        else:
                            self.cur.defines.add(w)
                else:
                    for w in _idents_under(tgt, src, cap=8):
                        if w not in NOISE:
                            self.cur.defines.add(w)
                    ty = _field(node, _F_TYPE)
                    cls = ""
                    if ty is not None:
                        ids = _idents_under(ty, src, cap=1)
                        cls = ids[0] if ids else ""
                    elif val is not None and _kind_is(val, _W_CALL):
                        f2 = val.child_by_field_name("function") or (
                            val.named_children[0] if val.named_children else None)
                        cls = _last_name(f2, src) if f2 is not None else ""
                    if cls:
                        for w in _idents_under(tgt, src, cap=4):
                            self.cur.types[w] = cls              # rules 2, 3
                        self.cur.uses.add(cls)

        elif _kind_is(node, _W_MEMBER):
            self._member_read(node)

        elif _is_ident(node):
            w = _word(_txt(node, src))
            if w and w not in NOISE and len(w) > 1:
                self.cur.uses.add(w)

        for ch in node.children:
            self.walk(ch)
        if pushed:
            self.stack.pop()
            self.recv.pop()
            self.spans.pop()

    # -- rule 1 ------------------------------------------------------------
    def _receiver_is_self(self, node):
        r = _field(node, _F_RECV)
        if r is None:
            return False
        if _is_ident(r):
            return bool(self.recv[-1]) and \
                _word(_txt(r, self.src)) == self.recv[-1]
        #: A KEYWORD, NOT A NAME. `this` in JavaScript, Java, C# and PHP is a
        #: node the grammar does not call an identifier, and that is precisely
        #: what distinguishes it from an ordinary receiver.
        return r.child_count == 0 and not _is_ident(r)

    def _member_write(self, node):
        prop = _field(node, _F_PROP)
        w = _word(_txt(prop, self.src)) if prop is not None else ""
        if not w:
            return
        if self._receiver_is_self(node):
            c = self.cls_scope()
            if c is not None:
                c.attrs.add(w)
                c.defines.add(w)
                return
        self.cur.defines.add(w)

    def _member_read(self, node):
        prop = _field(node, _F_PROP)
        w = _word(_txt(prop, self.src)) if prop is not None else ""
        if w and w not in NOISE and len(w) > 1:
            if self._receiver_is_self(node):
                c = self.cls_scope()
                if c is not None:
                    c.defines.add(w)
            self.cur.uses.add(w)


def _tsname(node, src):
    """The name of a definition, looking UP when the node does not carry one.

    Go writes `type Queue struct { items []int }`: the class node is the
    anonymous `struct_type`, and the name is on the `type_spec` above it. The
    shape fallback, asked about the struct alone, answered `items` -- the
    struct's first field -- so every Go type was named after its first member.
    The same shape holds for Rust type aliases and C `typedef struct`.
    """
    import tsgraph
    if node.child_by_field_name("name") is None:
        up, hops = node.parent, 0
        while up is not None and hops < 2:
            nm = up.child_by_field_name("name")
            if nm is not None:
                t = _word(_txt(nm, src))
                if t:
                    return t
            up, hops = up.parent, hops + 1
    return tsgraph._name_of(node, src)


def _receiver_type(node, src):
    """The type a definition hangs off, where the grammar states it as a
    field. Go's `func (q *Queue) Push(...)` is a top-level definition whose
    OWNER is written in the receiver -- so without this every Go method is a
    free function and `Queue` owns nothing."""
    r = node.child_by_field_name("receiver")
    if r is None:
        return ""
    #: The receiver is `(q *Queue)`: the TYPE is the last identifier in it,
    #: the binding name the first.
    ids = _idents_under(r, src, cap=8)
    return ids[-1] if ids else ""


# ---------------------------------------------------------------- build --
def _parse_one(arg):
    """One file -> plain rows. TOP LEVEL and PICKLABLE, because Windows spawns
    workers rather than forking, and a closure or a bound method cannot cross
    that boundary. Scope objects carry `parent` links, so they are flattened to
    `parent_qname` here and rebuilt in the parent process."""
    path, rel = arg
    try:
        import tsgraph
        parser, lang = tsgraph.parser_for(path)
        if parser is None:
            return rel, []
        raw = open(path, "rb").read()
        tree = parser.parse(raw)
        fk, ck, _dec = tsgraph.kinds_for(lang)
    except Exception:                                          # noqa: BLE001
        return rel, []
    scopes = {}
    try:
        _Walk(rel, raw, fk, ck, scopes).walk(tree.root_node)
    except RecursionError:
        #: A generated file can nest past the interpreter's limit. What was
        #: collected before the wall is still true; dropping the file is not.
        pass
    except Exception:                                          # noqa: BLE001
        return rel, []
    out = []
    for q, s in scopes.items():
        #: A DEFINITION DOES NOT USE ITS OWN NAME. The name token is an
        #: identifier leaf like any other, so the walk sees it; leaving it in
        #: `uses` puts every function into its own vocabulary and makes
        #: `container` claim the name is "about" the thing it names.
        s.uses.discard(s.name)
        out.append((q, s.kind, s.name, s.file, s.line,
                    s.parent.qname if s.parent is not None else None,
                    sorted(s.defines), sorted(s.uses), sorted(s.calls),
                    sorted(s.bases), sorted(s.attrs), dict(s.types)))
    return rel, out


def source_files(root, skip_tests=True):
    """Every file this engine can parse, in every language it has a grammar
    for. `filesel` already decides what counts as source for the index; the
    linker must agree with it or the two disagree about what the project IS."""
    try:
        import filesel
        paths = filesel.walk_source(root, skip_tests=skip_tests, verbose=False)
    except Exception:                                          # noqa: BLE001
        import fastbuild
        paths = fastbuild.py_files(root)
    out = []
    for path in paths:
        rel = os.path.relpath(path, root).replace(os.sep, "/")
        base = os.path.basename(rel).lower()
        if skip_tests and ("test" in base or "/tests/" in "/" + rel):
            continue
        out.append((path, rel))
    return out


#: ONE `Linker` PER CORPUS STATE PER PROCESS.
#:
#: The disk cache holds the PARSE. Everything after it -- rebuilding a `Scope`
#: with six set()/dict() constructions per definition, then `defined_in` and
#: `by_short` over all of them -- is redone on every call, cache hit or not,
#: and it is 7.6 s on a 14,065-scope corpus.
#:
#: One case calls this FOUR times with the same root (`hybrid.main` for
#: `cpg.render`, `rig` at three sites), and every call after the first is that
#: 7.6 s spent to produce an object identical to the one already in hand. A
#: `Linker` is read-only once constructed -- `vocab`, `resolve`, `context` and
#: `where_used` all build new containers and never touch `self` -- so the
#: callers can share one.
#:
#: THE KEY IS THE CORPUS, NOT THE PATH. Keying on `root` alone would assume
#: the tree cannot change while the process runs, and it can: the agent lane
#: edits files and re-derives. So this reuses the SAME `extra` string the disk
#: cache is keyed on -- the file list, each file's size and mtime -- which
#: makes the memo exactly as correct as the on-disk cache the pipeline already
#: trusts, and there is only one definition of the key rather than two that
#: can drift. Computing it costs ~16 ms against the 7.6 s it saves.
#:
#: `verbose` is deliberately not in the key: it only decides whether the
#: summary line prints, so a cached hit prints nothing.
_BUILT: dict = {}


def build(root, skip_tests=True, verbose=True, workers=None, cache=True):
    """-> Linker over every parsable file under `root`.

    Parsed in parallel and cached to disk: the pipeline pauses for a model and
    is re-run to resume, so this was being paid on every resume. The assembled
    `Linker` is then held per corpus state per process -- see `_BUILT` above.
    """
    import fastbuild
    jobs = source_files(root, skip_tests=skip_tests)

    def _do():
        return fastbuild.pmap(_parse_one, jobs, workers=workers,
                              verbose=verbose, label="linker")

    memo = None
    if cache:
        #: THE CACHE KEY MUST NAME THE FILES THAT WERE PARSED.
        #:
        #: `fastbuild.fingerprint` counts `*.py`, so on a corpus with no
        #: Python it was constant -- the fingerprint could not change when the
        #: corpus did, and a stale linker would have been served forever. The
        #: file list this build actually walked goes into the key.
        import hashlib
        h = hashlib.sha1()
        for path, rel in jobs:
            try:
                st = os.stat(path)
                h.update(f"{rel}|{st.st_size}|{int(st.st_mtime)}".encode())
            except OSError:
                h.update(f"{rel}|?".encode())
        extra = (f"ts2|skip_tests={skip_tests}|"
                 f"{len(jobs)}|{h.hexdigest()[:16]}")
        memo = (os.path.abspath(root), extra)
        hit = _BUILT.get(memo)
        if hit is not None:
            return hit
        rows = fastbuild.cached("linker", root, _do, extra=extra,
                                verbose=verbose)
    else:
        rows = _do()

    scopes = {}
    pending = []
    for _rel, items in rows:
        for (q, kind, name, file, line, pq, defines, uses, calls,
             bases, attrs, types) in items:
            sc = Scope(kind, name, q, file, line, None)
            sc.defines = set(defines); sc.uses = set(uses)
            sc.calls = set(calls); sc.bases = set(bases)
            sc.attrs = set(attrs); sc.types = dict(types)
            scopes[q] = sc
            pending.append((q, pq))
    for q, pq in pending:
        if pq is not None:
            scopes[q].parent = scopes.get(pq)
    out = Linker(scopes, verbose=verbose)
    if memo is not None:
        #: BOUNDED. A process searches one corpus, and an edit to it makes a
        #: new key rather than replacing the old one -- so this has to forget,
        #: or a long agent session accumulates a Linker per edit.
        if len(_BUILT) >= 4:
            _BUILT.clear()
        _BUILT[memo] = out
    return out


class Linker:
    def __init__(self, scopes, verbose=True):
        self.scopes = scopes
        #: name -> the scopes that DEFINE it. This is what makes a call
        #: resolvable and a token disambiguable.
        self.defined_in = defaultdict(set)
        for q, s in scopes.items():
            for n in s.defines:
                self.defined_in[n].add(q)
            if s.kind in ("class", "function", "method"):
                self.defined_in[s.name].add(q)
        #: THE RANKER SPEAKS `rel::name`, NOT `rel::Class::name`.
        #:
        #: `web.func_of` gives a line the name of its innermost def, so a
        #: candidate key is `parser/parser.py::expect`. This linker qualifies a
        #: method by its class -- `parser/parser.py::Parser::expect`. Without
        #: this index `context()` silently returned the empty set for EVERY
        #: method in the project, which is most of the code, and the caller
        #: could not tell that from "this function has no context".
        self.by_short = defaultdict(list)
        for q, s in scopes.items():
            if s.kind in ("function", "method", "class"):
                self.by_short[f"{s.file}::{s.name}"].append(q)
        if verbose:
            k = defaultdict(int)
            for s in scopes.values():
                k[s.kind] += 1
            print("  linker: " + ", ".join(f"{v} {n}" for n, v in
                                           sorted(k.items(), key=lambda x: -x[1])))

    # ---- the vocabulary view, in the shape c2e_web consumes ---------------
    def vocab(self, hops=0, cap=400):
        """-> (contains, container). A scope's vocabulary is what it DEFINES,
        USES and CALLS -- everything it is about, not everything bound in it.

        `hops` adds the vocabulary of what it calls: `main` -> `_parse_program`
        -> `peek`. It widens deliberately; `cap` stops a hub swallowing the
        project."""
        contains = {}
        for q, s in self.scopes.items():
            key = s.name if s.kind != "module" else s.qname
            v = {w for w in (s.defines | s.uses | s.calls | s.attrs | s.bases)
                 if len(w) > 1 and w not in NOISE}
            if not v:
                continue
            contains.setdefault(key, set()).update(v)
        for _h in range(max(0, hops)):
            grown = {}
            for q, s in self.scopes.items():
                key = s.name if s.kind != "module" else s.qname
                own = contains.get(key)
                if not own or len(own) >= cap:
                    continue
                extra = set()
                for callee in s.calls:
                    extra |= contains.get(callee.rsplit(".", 1)[-1], set())
                    if len(own) + len(extra) >= cap:
                        break
                if extra:
                    grown[key] = own | extra
            contains.update(grown)
        container = defaultdict(set)
        for c, names in contains.items():
            for n in names:
                container[n].add(c)
        return contains, dict(container)

    # ---- the question a ranker actually wants to ask ----------------------
    def resolve(self, key):
        """`rel::name` or a full qname -> every scope it could mean."""
        if key in self.scopes:
            return [key]
        return list(self.by_short.get(key, ()))

    def context(self, qname, hops=1, cap=300):
        """Everything this scope is about: its own vocabulary, its class's, and
        what it calls, out to `hops`."""
        start = self.resolve(qname)
        if not start:
            return set()
        seen = set()
        frontier = set(start)
        for _ in range(max(1, hops) + 1):
            nxt = set()
            for q in frontier:
                sc = self.scopes.get(q)
                if sc is None:
                    continue
                seen |= (sc.defines | sc.uses | sc.calls | sc.attrs)
                if sc.parent is not None:
                    seen |= sc.parent.attrs
                for c in sc.calls:
                    nxt |= self.defined_in.get(c.rsplit(".", 1)[-1], set())
                if len(seen) > cap:
                    break
            frontier = nxt - set(start)
            if not frontier or len(seen) > cap:
                break
        return {w for w in seen if len(w) > 1 and w not in NOISE}

    def where_used(self, name):
        return {q for q, s in self.scopes.items()
                if name in s.uses or name in s.calls}
