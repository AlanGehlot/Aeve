"""The compact graph, built from tree-sitter instead of Python's `ast`.

WHY THIS EXISTS. `cpg.decisions` parsed with `ast`, so every language but
Python produced an empty graph. Measured on a repository with C++ in it: a
file the corpus indexed fine (`flat.cpp`, five functions found) yielded zero
functions, zero decisions, zero vars and zero mutates -- the model was shown a
name with nothing attached, missing exactly the signal that recovered the
hardest Django cases.

WHY NOT THE `.scm` FILES. They were the obvious route and they are the reason
the bug was invisible: `cpp/locals.scm` captures

    (field_declaration declarator: (function_declarator (field_identifier) ...))

which is a method DECLARATION, and says nothing about a `function_definition`
with a body inside a `struct` -- which is how the C++ in that repo is written,
and why `brainfuck.cpp` and `ast_eval.cpp` reported 0 of 189 and 0 of 262 lines
attributed to any function. The query files are a per-language artefact
maintained for editor highlighting; their coverage of "what is a definition"
varies, and where it is thin the failure is silent.

NODE TYPES ARE THE STABLE PART. tree-sitter grammars converge on the same
names -- `if_statement`, `while_statement`, `function_definition`,
`class_specifier` -- because they are generated from language specs that use
the same words. So the walk below keys on node TYPE and on field names, which
holds across the 371 grammars the language pack ships, and needs no query file
at all. A grammar that names something differently loses that one construct
rather than the whole file.

PYTHON KEEPS ITS `ast` PATH. It is exact, it is already validated on the whole
SWE-bench run, and `self.x` mutation detection has no cross-language analogue.
This module is what happens for everything else.
"""
from __future__ import annotations

import os
from collections import defaultdict

#: THE GRAMMAR IS ASKED, NOT TOLD.
#:
#: The first version listed node types -- `function_definition`,
#: `if_statement`, and so on. Measured across six languages that list was
#: C/Java/JS-shaped and simply wrong elsewhere: Rust says `if_expression` not
#: `if_statement` (0 decisions found), Ruby says `method` not
#: `function_definition` (nothing found at all), PHP likewise. A hand-written
#: list of node types is a hardcoded language bet wearing a generic hat.
#:
#: Every tree-sitter Language exposes its own node kinds -- 265 of them for
#: Ruby -- so the sets below are BUILT PER LANGUAGE from that vocabulary, by
#: the words a grammar author would use. A language that names a construct
#: unusually loses that construct, not the file.
_FUNC_W = ("function", "method", "subroutine", "procedure", "constructor",
           "lambda", "closure", "func", "def")
_CLASS_W = ("class", "struct", "interface", "trait", "impl", "module",
            "object", "enum", "protocol", "record", "union", "namespace")
#: a decision is named by what it decides, and that word comes FIRST
_DECIDE_W = ("if", "elif", "elsif", "unless", "while", "until", "for",
             "foreach", "switch", "case", "when", "match", "cond",
             "conditional", "ternary", "guard", "try", "catch", "rescue",
             "loop", "do", "select", "assert", "with")
#: A kind can mention a definition word and not be one. The two sides need
#: different exclusions: `function_type` and `function_declarator` are not
#: functions, while `struct_type` IS how Go names a struct -- so excluding
#: "type" for both lost every Go class.
_NOT_FUNC = ("parameter", "identifier", "name", "signature", "call",
             "invocation", "argument", "type", "modifier", "attribute",
             "annotation", "reference", "pattern", "list", "clause", "body",
             "declarator", "specifier_qualifier", "undef")
_NOT_CLASS = ("parameter", "identifier", "name", "reference", "access",
              "constant", "variable", "directive", "bound", "arm", "case",
              "assignment", "expression", "fragment", "elem")
#: THE FILE ROOT IS NOT A CLASS. Python names its root `module`, which
#: contains a class word -- so the root matched, claimed every line, and the
#: name fallback christened the file after its first import.
_ROOTK = ("module", "source_file", "program", "translation_unit",
          "compilation_unit", "source", "document", "chunk", "fragment")

_KINDS = {}


def kinds_for(lang):
    """-> (func kinds, class kinds, {decision kind: label}) for one grammar."""
    if lang in _KINDS:
        return _KINDS[lang]
    func, klass, dec = set(), set(), {}
    try:
        import tree_sitter_language_pack as tslp
        L = tslp.get_language(lang)
        #: NAMED KINDS ONLY. Every grammar also registers its literal keywords
        #: as anonymous kinds -- `if`, `class`, `do` -- and those are tokens,
        #: not nodes you can walk into. Taking them made `class` a class and
        #: `do` a decision, matching nothing and drowning the real kinds.
        kinds = [L.node_kind_for_id(i) for i in range(L.node_kind_count)
                 if L.node_kind_is_named(i)]
    except Exception:                                          # noqa: BLE001
        kinds = []
    for k in kinds:
        if not k or not k.isidentifier() or k.startswith("_"):
            continue          # hidden rules are grammar internals
        if "repeat" in k or k.endswith(("_comment", "_literal")):
            continue          # generated helper rules, not constructs
        low = k.lower()
        head = low.split("_")[0]
        if head in _DECIDE_W and not any(b in low for b in ("clause", "body")):
            dec[k] = head
            continue
        if any(w in low for w in _FUNC_W) and \
                not any(b in low for b in _NOT_FUNC):
            func.add(k)
        elif any(w in low for w in _CLASS_W) and \
                not any(b in low for b in _NOT_CLASS) and low not in _ROOTK:
            klass.add(k)
    _KINDS[lang] = (func, klass, dec)
    return _KINDS[lang]


#: What a decision GATES -- the same tiny vocabulary `cpg` uses, because these
#: are the only ways a mutated predicate becomes something a user can see.
#: Matched on the head word too, so `return_expression` counts as a return.
GATE_W = (("return", ("return",)), ("raise", ("raise", "throw", "panic")),
          ("loop", ("while", "for", "loop", "until", "do")),
          ("assign", ("assignment", "declaration", "declarator", "let", "var")),
          ("call", ("call", "invocation")),
          ("break", ("break", "continue", "next", "redo")))

EXT2LANG = {
    ".py": "python", ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript",
    ".ts": "typescript", ".tsx": "tsx", ".c": "c", ".h": "cpp", ".hpp": "cpp",
    ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp", ".java": "java", ".go": "go",
    ".rs": "rust", ".rb": "ruby", ".php": "php", ".cs": "csharp",
    ".swift": "swift", ".kt": "kotlin", ".scala": "scala", ".lua": "lua",
    ".sh": "bash", ".pl": "perl", ".r": "r", ".jl": "julia", ".dart": "dart",
    ".ex": "elixir", ".exs": "elixir", ".hs": "haskell", ".ml": "ocaml",
    ".zig": "zig", ".nim": "nim", ".sql": "sql", ".vue": "vue",
}
_PARSERS = {}


def parser_for(path):
    lang = EXT2LANG.get(os.path.splitext(path)[1].lower())
    if not lang:
        return None, None
    if lang not in _PARSERS:
        try:
            import tree_sitter_language_pack as tslp
            _PARSERS[lang] = tslp.get_parser(lang)
        except Exception:                                       # noqa: BLE001
            _PARSERS[lang] = None
    return _PARSERS[lang], lang


def _ends(node, names):
    """Exact membership: the sets are the grammar's own kinds now."""
    return node.type in names


def _text(node, src):
    return src[node.start_byte:node.end_byte].decode("utf-8", "replace")


def _name_of(node, src):
    """The identifier a definition binds, by field first and by shape second."""
    for field in ("name", "declarator", "alias"):
        ch = node.child_by_field_name(field)
        while ch is not None:
            #: A LEAF UNDER THE `name` FIELD *IS* THE NAME, whatever the
            #: grammar calls its token. Enumerating type names missed PHP,
            #: whose node is simply `name`; the shape is the reliable part.
            if ch.child_count == 0:
                return _text(ch, src)
            if ch.type in ("identifier", "field_identifier", "type_identifier",
                           "property_identifier", "constructor", "constant"):
                return _text(ch, src)
            nxt = ch.child_by_field_name("declarator") or \
                ch.child_by_field_name("name")
            if nxt is None:
                #: a `function_declarator` wraps the name one level down
                ids = [c for c in ch.children
                       if c.type in ("identifier", "field_identifier")]
                return _text(ids[0], src) if ids else ""
            ch = nxt

    #: NOT EVERY GRAMMAR HAS A `name` FIELD.
    #:
    #: Kotlin's `function_declaration` and Julia's `function_definition` carry
    #: the name as an ordinary child (Julia buries it inside a `signature`),
    #: so asking for the field returned nothing and both languages produced no
    #: functions at all. The shape that IS universal: the first identifier-like
    #: leaf inside the definition, before its parameters or body.
    #: A DEFINITION'S NAME IS ON ITS OWN FIRST LINE. Without that bound the
    #: search walks the whole body and returns the first identifier it meets.
    first_line = node.start_point[0]
    stop = {"parameters", "parameter_list", "block", "body", "function_body",
            "class_body", "statement_block", "argument_list"}
    stack = list(node.children)
    while stack:
        ch = stack.pop(0)
        if ch.type in stop or ch.start_point[0] != first_line:
            break
        if ch.is_named and ch.child_count == 0 and \
                ("identifier" in ch.type or ch.type in ("name", "constant")):
            t = _text(ch, src)
            if t and t.isidentifier():
                return t
        if ch.is_named and ch.child_count and ch.type not in stop:
            stack = list(ch.children) + stack
    return ""


def _short(s, cap=52):
    s = " ".join(str(s).split())
    return s if len(s) <= cap else s[:cap - 1] + "…"


def _gates(node, src):
    """What this decision's body can cause. Matched on the HEAD WORD of the
    node kind, so `return_expression` and `return_statement` both count."""
    out, seen, stack = [], set(), list(node.children)
    while stack:
        n = stack.pop()
        low = n.type.lower()
        for label, words in GATE_W:
            if label in seen:
                continue
            if any(low == w or low.startswith(w + "_") or
                   low.endswith("_" + w) for w in words):
                out.append(label)
                seen.add(label)
        if len(seen) < len(GATE_W):
            stack.extend(n.children)
    return out or ["-"]


def decisions(path, src_text=None):
    """Same 5-tuple as `cpg.decisions`, for any language with a grammar.

    -> ({fn: [(line, text, gates, kind)]}, {fn: sig}, {fn: [vars]},
        {fn: [mutated fields]}, {fn: class})
    """
    p, lang = parser_for(path)
    if p is None:
        return {}, {}, {}, {}, {}
    try:
        raw = (src_text if src_text is not None
               else open(path, "rb").read().decode("utf-8", "replace"))
        src = raw.encode("utf-8")
        tree = p.parse(src)
    except Exception:                                           # noqa: BLE001
        return {}, {}, {}, {}, {}

    FUNCK, CLASSK, DECK = kinds_for(lang)
    dec = defaultdict(list)
    sig, names, muts, cls = {}, defaultdict(dict), defaultdict(dict), {}

    #: A TOP-LEVEL BINDING IS A DEFINITION TOO.
    #:
    #: The pipeline's unit is the function, so code that is not inside one is
    #: invisible: measured on a real repository, `generate_grammars.py` is 417
    #: lines with no `def` at all -- a module-level dict of code templates --
    #: and `check_tokens.py` is a 14-line script. Six of twenty planted bugs
    #: lived in those two files and could never become candidates at any rank.
    #:
    #: A module-level `name = {...}` binds a name to a body, which is what a
    #: definition is. So it opens a scope named after what it binds, and
    #: whatever is left over at the top level becomes `<module>` -- addressable
    #: rather than absent.
    ASSIGN = ("assignment", "assignment_expression", "augmented_assignment",
              "short_var_declaration", "variable_declaration", "let_declaration",
              "expression_statement", "variable_declarator", "init_declarator")

    def _binding(node):
        if node.type not in ASSIGN:
            return ""
        n = node
        if n.type == "expression_statement" and n.child_count == 1:
            n = n.children[0]
            if n.type not in ASSIGN:
                return ""
        lhs = n.child_by_field_name("left") or n.child_by_field_name("name") \
            or n.child_by_field_name("declarator")
        if lhs is None or lhs.child_count:
            return ""
        t = _text(lhs, src)
        return t if t.isidentifier() else ""

    def walk(node, fn, klass):
        if not fn and node.parent is not None and \
                node.parent.parent is None:
            b = _binding(node)
            if b:
                fn = b
                sig.setdefault(b, "  [module-level binding]")
                cls.setdefault(b, "")
        #: A DEFINITION OPENS A SCOPE. Everything below belongs to it until the
        #: next one, which is what makes a nested helper the owner of its own
        #: lines rather than its parent's -- the same rule the Python path uses.
        if node.type in FUNCK:
            nm = _name_of(node, src)
            if nm:
                fn, klass_here = nm, klass
                cls.setdefault(nm, klass_here or "")
                params = node.child_by_field_name("parameters")
                sig.setdefault(nm, _short(_text(params, src), 60) if params else "()")
        elif node.type in CLASSK:
            nm = _name_of(node, src)
            if nm:
                klass = nm
        if fn:
            #: A DATA TABLE DECIDES TOO.
            #:
            #: Making a module-level binding reachable was not enough: it
            #: rendered as a bare name with no rows under it, and lost every
            #: time to a file full of `if`s. A dict of code templates has no
            #: predicates -- its ENTRIES are what a bug lives in, and a missing
            #: colon in `'for {var} in {collection}:'` is exactly as mutable as
            #: a flipped comparison.
            #:
            #: `pair`, `key_value_pair`, `keyword_item`, `field_initializer`:
            #: every grammar names this construct with one of those words, so
            #: the test is on the word, not on a list of node types.
            low = node.type.lower()
            if any(w in low for w in ("pair", "key_value", "entry",
                                      "field_initializer", "keyword_item")):
                key = node.child_by_field_name("key") or \
                    node.child_by_field_name("name") or \
                    (node.children[0] if node.children else None)
                val = node.child_by_field_name("value")
                if key is not None:
                    dec[fn].append((node.start_point[0] + 1,
                                    _short(_text(key, src), 24) + ": " +
                                    _short(_text(val, src), 46) if val is not None
                                    else _short(_text(key, src), 30),
                                    ["entry"], "entry"))
            kind = DECK.get(node.type)
            if kind:
                cond = (node.child_by_field_name("condition")
                        or node.child_by_field_name("value")
                        or node.child_by_field_name("subject"))
                txt = _short(_text(cond, src)) if cond is not None else \
                    _short(_text(node, src).split("\n")[0], 46)
                dec[fn].append((node.start_point[0] + 1, txt,
                                _gates(node, src), kind))
        #: NAMES ARE COLLECTED EVEN OUTSIDE A FUNCTION.
        #:
        #: A struct's fields are declared at class level, where `fn` is empty.
        #: Guarding this on `fn` meant the member set was always empty, so
        #: every `tape_map[dp] = x` was discarded as a write to a local and
        #: `mutates` came out blank for every C++ file.
        if True:
            if node.type in ("assignment", "assignment_expression",
                             "augmented_assignment", "short_var_declaration",
                             "init_declarator", "variable_declarator",
                             "let_declaration", "field_declaration"):
                lhs = node.child_by_field_name("left") or \
                    node.child_by_field_name("declarator") or \
                    node.child_by_field_name("name")
                if lhs is not None:
                    t = _text(lhs, src)
                    for part in t.replace("[", ".").replace("]", "").split("."):
                        part = part.strip().strip("*&")
                        if part.isidentifier() and not part.startswith("__"):
                            names[fn].setdefault(part, None)
                    #: MUTATION, WITHOUT A `self` CONVENTION. Outside Python
                    #: there is no universal receiver name, but a write whose
                    #: target is a FIELD access (`x.y = ...`, `this->y = ...`)
                    #: is still a write to state that outlives the call.
                    tgt = lhs
                    #: `tape_map[ip] = x` writes to `tape_map`. A subscript is
                    #: the ordinary way array-shaped state is changed in C-like
                    #: languages, and the member it indexes is the thing that
                    #: outlives the call -- so unwrap to the base name.
                    while tgt is not None and tgt.type in (
                            "subscript_expression", "subscript",
                            "pointer_expression", "parenthesized_expression"):
                        tgt = (tgt.child_by_field_name("argument")
                               or tgt.child_by_field_name("value")
                               or (tgt.children[0] if tgt.children else None))
                    if tgt is not None:
                        if tgt.type in ("field_expression", "attribute",
                                        "member_expression"):
                            f = (tgt.child_by_field_name("field")
                                 or tgt.child_by_field_name("attribute"))
                            if f is not None:
                                muts[fn].setdefault(_text(f, src), None)
                        elif tgt.type in ("identifier", "field_identifier"):
                            #: a bare name is state only if the enclosing type
                            #: declares it -- recorded and filtered below.
                            muts[fn].setdefault("~" + _text(tgt, src), None)
        for ch in node.children:
            walk(ch, fn, klass)

    walk(tree.root_node, "", "")
    #: KEEP ONLY THE BARE NAMES THAT ARE REALLY MEMBERS. A local `int i` is not
    #: state; `tape_map` declared on the struct is. Members are the names
    #: declared at class level, which the same walk already collected.
    #: MEMBERS ARE WHAT IS DECLARED OUTSIDE ANY FUNCTION. `tape_map` is a
    #: field of the struct, so it is collected under the empty scope; `ptr` is
    #: a local and is collected under its function. Testing "is it a local"
    #: instead fails, because `tape_map[ptr] = x` records BOTH names in the
    #: function that writes them.
    member = set(names.get("", ()))
    for f in list(muts):
        muts[f] = {k[1:] if k.startswith("~") else k: None
                   for k in muts[f]
                   if not k.startswith("~") or k[1:] in member}
    names.pop("", None)
    muts.pop("", None)      # class-level fields belong to no function
    return (dict(dec), sig, {k: list(v) for k, v in names.items()},
            {k: list(v) for k, v in muts.items()}, cls)


def func_map(path, src_text=None):
    """{0-based line: innermost enclosing definition name}, for `func_of`."""
    p, lang = parser_for(path)
    if p is None:
        return {}
    try:
        raw = (src_text if src_text is not None
               else open(path, "rb").read().decode("utf-8", "replace"))
        src = raw.encode("utf-8")
        tree = p.parse(src)
    except Exception:                                           # noqa: BLE001
        return {}
    FUNCK, CLASSK, _ = kinds_for(lang)
    out = {}
    ASSIGN = ("assignment", "assignment_expression", "augmented_assignment",
              "short_var_declaration", "variable_declaration",
              "let_declaration", "expression_statement", "variable_declarator")

    def _binding(node):
        if node.type not in ASSIGN:
            return ""
        n = node
        if n.type == "expression_statement" and n.child_count == 1:
            n = n.children[0]
            if n.type not in ASSIGN:
                return ""
        lhs = n.child_by_field_name("left") or n.child_by_field_name("name") \
            or n.child_by_field_name("declarator")
        if lhs is None or lhs.child_count:
            return ""
        t = _text(lhs, src)
        return t if t.isidentifier() else ""

    def walk(node, cur):
        if not cur and node.parent is not None and node.parent.parent is None:
            b = _binding(node)
            if b:
                cur = b
        if node.type in FUNCK:
            nm = _name_of(node, src)
            if nm:
                cur = nm
        elif node.type in CLASSK:
            nm = _name_of(node, src)
            if nm and not cur:
                cur = nm
        if cur:
            #: INNERMOST WINS. The walk goes parents first, so a plain
            #: assignment lets each nested definition overwrite its parent's
            #: claim. `setdefault` gave the enclosing `struct` every line in
            #: the file and reported one "function" for 189 lines.
            for ln in range(node.start_point[0], node.end_point[0] + 1):
                out[ln] = cur
        for ch in node.children:
            walk(ch, cur)

    walk(tree.root_node, "")
    #: EVERYTHING ELSE AT THE TOP LEVEL IS `<module>`. A script with no
    #: definitions at all is still somewhere a bug can be, and a line that
    #: belongs to no candidate is a line no stage can ever return.
    body = [ln for ln in range(tree.root_node.end_point[0] + 1)
            if not out.get(ln)]
    for ln in body:
        out[ln] = "<module>"
    return out
