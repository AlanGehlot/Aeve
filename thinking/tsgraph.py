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
             "declarator", "specifier_qualifier", "undef", "field", "property")
#: A CLASS IS A THING THAT OWNS METHODS. Testing class before function (so
#: `class_definition` stops being a function) let three families of noise in,
#: and each one becomes a bogus scope in `linker`:
#:   `constructor_declaration`  -- contains "struct". It is a function.
#:   `class_body`, `enum_body`  -- the container's contents, not the container
#:   `class_heritage`, `superclass`, `class_modifier`, `enumerator_list`
#:                              -- parts of a class declaration, not one
_NOT_CLASS = ("parameter", "identifier", "name", "reference", "access",
              "constant", "variable", "directive", "bound", "arm", "case",
              "assignment", "expression", "fragment", "elem",
              "construct", "body", "clause", "list", "modifier", "heritage",
              "superclass", "storage", "symbol", "pattern", "suffix",
              "initializer", "constraint")
#: THE FILE ROOT IS NOT A CLASS. Python names its root `module`, which
#: contains a class word -- so the root matched, claimed every line, and the
#: name fallback christened the file after its first import.
_ROOTK = ("module", "source_file", "program", "translation_unit",
          "compilation_unit", "source", "document", "chunk", "fragment",
          #: DATA LITERALS ARE NOT DEFINITIONS. Matched on the WHOLE kind
          #: name, never a substring, so Scala's `object_definition` and
          #: Kotlin's `object_declaration` -- which really are class-like --
          #: keep their place while JSON's bare `object` loses its. Without
          #: this, `json` reports one class kind, the grammar reads as code,
          #: and every `.json` in the tree becomes a candidate.
          "object", "array", "pair", "table", "mapping", "sequence")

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
        #: CLASS IS TESTED FIRST. `class_definition` contains "def" and was
        #: claimed by the function branch, so every Python class was filed as
        #: a function -- and a class that is not a class owns no methods, so
        #: the rule that `self.x` belongs to the enclosing class could never
        #: fire on the language it was written for. No function word is also
        #: a class word, so the reverse collision cannot happen.
        if any(w in low for w in _CLASS_W) and \
                not any(b in low for b in _NOT_CLASS) and low not in _ROOTK:
            klass.add(k)
        elif any(w in low for w in _FUNC_W) and \
                not any(b in low for b in _NOT_FUNC):
            func.add(k)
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
_EXTMAP = None


def _slug(name):
    """A pygments lexer name -> the grammar name the pack would use.

    `C++` and `C#` must not both collapse onto `c`: every C++ extension mapped
    to the C grammar and 25 of 35 C++ constructs were lost. The operator
    characters carry meaning, so they are spelled out before the rest is
    stripped.
    """
    n = str(name).strip().lower().replace("++", "pp").replace("#", "sharp")
    out = "".join(ch if ch.isalnum() else "_" for ch in n)
    return "_".join(x for x in out.split("_") if x)


def _extmap():
    """extension -> grammar name, DERIVED, not typed.

    pygments knows which extensions belong to which language (598 lexers);
    the language pack knows which languages it can parse (371 grammars). The
    intersection is the set this engine can actually walk, and it is computed
    at import instead of maintained by hand -- a hand-written table is where
    `.jsx`, `.mts` and every language nobody happened to think of go to die.

    `EXT2LANG` stays as the curated override: where a hand-picked grammar
    beats the derived one (`.h` is more often C++ than C in real corpora), the
    curated answer wins.
    """
    global _EXTMAP
    if _EXTMAP is not None:
        return _EXTMAP
    m = {}
    try:
        import tree_sitter_language_pack as tslp
        have = {str(x) for x in tslp.SupportedLanguage.__args__}
    except Exception:                                           # noqa: BLE001
        have = set()
    if have:
        try:
            from pygments.lexers import get_all_lexers
            for name, aliases, patterns, _mimes in get_all_lexers():
                cands = [_slug(name)] + [_slug(a) for a in aliases]
                lang = next((c for c in cands if c in have), None)
                if not lang:
                    continue
                for pat in patterns:
                    if pat.startswith("*.") and "[" not in pat and "?" not in pat:
                        ext = pat[1:].lower()
                        #: FIRST LEXER WINS is wrong -- pygments lists
                        #: `Text`-ish lexers for common extensions. A grammar
                        #: whose own name matches the extension is the better
                        #: answer for that extension.
                        if ext not in m or lang == ext[1:]:
                            m[ext] = lang
        except Exception:                                       # noqa: BLE001
            pass
    #: A GRAMMAR NAMED AFTER AN EXTENSION CLAIMS IT. pygments has no lexer for
    #: Svelte, so `.svelte` had no grammar and thirteen components of a real
    #: project were not source at all -- even though the language pack ships a
    #: `svelte` grammar. A grammar's own name is the last derived answer, used
    #: only where nothing else claimed the extension.
    for lang in sorted(have):
        e = "." + lang
        if e not in m:
            m[e] = lang
    m.update(EXT2LANG)          # the curated table always wins
    _EXTMAP = m
    return m


def lang_for(path):
    """-> the grammar name for a path, or None."""
    return _extmap().get(os.path.splitext(str(path))[1].lower())


def parser_for(path):
    lang = lang_for(path)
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
                #: THE CLASS BODY IS A SCOPE OF ITS OWN -- `func_map` already
                #: says so (a field initialiser belongs to `Context`), and the
                #: rows have to agree with the map or the candidate the map
                #: names has nothing under it.
                if not fn:
                    fn = nm
                    sig.setdefault(nm, "  [class body]")
                    cls.setdefault(nm, "")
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
            #: A FIELD WITH A DEFAULT IS AN ENTRY TOO. `int str_len = 1;` in a
            #: struct body is `name = value` exactly as a dict entry is: the
            #: struct's own scope owns the line, and without a row for it the
            #: struct rendered as a bare name and a planted `= 1` for `= 0`
            #: could not be shown. Grammars call the slot `default_value`
            #: (C++ field), `value` (`init_declarator`), `default` (Python
            #: parameter); a declaration node carrying any of them, at class
            #: or module level, is an entry. Inside a function it is a local
            #: and is left to the decision rows.
            is_decl_entry = False
            if "declar" in low and (klass == fn or not klass):
                dv = (node.child_by_field_name("default_value")
                      or node.child_by_field_name("value")
                      or node.child_by_field_name("default"))
                is_decl_entry = dv is not None and node.child_by_field_name("declarator") is not None
            if is_decl_entry or any(w in low for w in ("pair", "key_value", "entry",
                                      "field_initializer", "keyword_item")):
                key = node.child_by_field_name("key") or \
                    node.child_by_field_name("name") or \
                    node.child_by_field_name("declarator") or \
                    (node.children[0] if node.children else None)
                val = (node.child_by_field_name("value")
                       or node.child_by_field_name("default_value")
                       or node.child_by_field_name("default"))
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
    #:
    #: UNLESS THE GRAMMAR CANNOT EXPRESS A DEFINITION AT ALL. JSON, TOML and
    #: textproto are tree-sitter languages, so the extension map admits them
    #: and every line lands in one `<module>` whose score is a sum over the
    #: whole file. On Chromium that put 24 cursor-icon `.json` files at the
    #: top of a scroll report -- a ranking of file length. The test is asked
    #: of the GRAMMAR, not of a list of extensions: a language with no
    #: function kinds and no class kinds describes data, and data has no
    #: enclosing candidate to return.
    if not FUNCK and not CLASSK:
        return out
    body = [ln for ln in range(tree.root_node.end_point[0] + 1)
            if not out.get(ln)]
    for ln in body:
        out[ln] = "<module>"
    return out


# ---------------------------------------------------------------- windows --
_TREES: dict = {}


def _tree_for(path, src_text=None):
    """Parse once per (path, content); the window is asked per line."""
    p, _lang = parser_for(path)
    if p is None:
        return None, None
    if src_text is None:
        try:
            src_text = open(path, encoding="utf-8", errors="replace").read()
        except OSError:
            return None, None
    key = (path, hash(src_text))
    if key not in _TREES:
        if len(_TREES) > 64:
            _TREES.clear()
        _TREES[key] = p.parse(src_text.encode("utf-8", "replace"))
    return _TREES[key], src_text


def window(path, line, src_text=None, siblings=1):
    """THE STRUCTURAL NEIGHBOURHOOD OF ONE LINE, from the grammar.

    A blind `+-3 lines` slice cuts a multi-line dict in half and shows the
    reader three lines of an unrelated statement. The parse tree says what a
    line's neighbourhood actually is:

      * the STATEMENT the line belongs to, whole -- the smallest named node
        containing the line whose parent is a body/block/module;
      * `siblings` statements before and after it, whole;
      * the FIRST LINE of every enclosing function and class -- the
        signatures, so the reader knows which object and which method this
        is without paying for their bodies.

    Returns a sorted list of 1-based line numbers, or [] when the file has no
    grammar. Works for any language `parser_for` knows; nothing here names a
    node kind -- a statement is "a child of a node that has many children",
    and the func/class kinds come from `kinds_for`.
    """
    tree, text = _tree_for(path, src_text)
    if tree is None:
        return []
    lang = EXT2LANG.get(os.path.splitext(path)[1].lower())
    func, klass, _dec = kinds_for(lang) if lang else (set(), set(), {})
    row = line - 1
    rows = text.split("\n")
    if row >= len(rows):
        return []
    ltxt = rows[row]
    c0 = len(ltxt) - len(ltxt.lstrip())
    c1 = max(c0, len(ltxt.rstrip()) - 1)
    #: THE LINE'S OWN EXTENT, not "column 0 to infinity" -- a range past the
    #: end of the line is only spanned by the enclosing block, and the window
    #: became the whole struct.
    node = tree.root_node.descendant_for_point_range((row, c0), (row, c1))
    if node is None:
        return []
    # climb to the statement: the highest ancestor that still starts on or
    # after the line's own statement -- i.e. stop below the first ancestor
    # that is a container of several children (a block, a body, the root)
    #: A STATEMENT IS A CHILD OF A CONTAINER. Climb while the parent has a
    #: single named child (an expression wrapped in an expression_statement,
    #: a declarator inside a declaration); stop at the first parent that
    #: holds several -- a block, a body, a table, the file. If that parent
    #: is itself a definition (a `def` holding its own body node), the line
    #: is the definition's header and the statement is the line itself.
    stmt = node
    while stmt.parent is not None:
        par = stmt.parent
        named = [c for c in par.children if c.is_named]
        if len(named) >= 2:
            break
        stmt = par
    def _span(n, cap):
        """A node's lines; a long node is its head, the target's vicinity and
        its tail -- a 40-line loop is not context, its first lines are."""
        lo, hi = n.start_point[0] + 1, n.end_point[0] + 1
        if hi - lo + 1 <= cap:
            return set(range(lo, hi + 1))
        keep = set(range(lo, lo + max(2, cap // 2)))
        keep |= set(range(max(lo, line - 2), min(hi, line + 2) + 1))
        keep.add(hi)
        return keep
    lines = _span(stmt, 12)
    par = stmt.parent
    if par is not None:
        sibs = [c for c in par.children if c.is_named]
        if stmt in sibs:
            k = sibs.index(stmt)
            for j in range(max(0, k - siblings), min(len(sibs), k + siblings + 1)):
                if j != k:
                    lines |= _span(sibs[j], 6)
    #: THE HEAD LINE OF EVERY ENCLOSING CONSTRUCT -- the def and class
    #: signatures, and also the `for` / `with` / `if` / `name = {` that owns
    #: the statement. A construct is anything that spans more than one line;
    #: no node kind is named. `if not fn.endswith(...)` reads differently
    #: under `for fn in os.listdir('codegen/grammar'):` than alone.
    anc = stmt.parent
    while anc is not None and anc.parent is not None:
        if anc.end_point[0] > anc.start_point[0]:
            lines.add(anc.start_point[0] + 1)
        anc = anc.parent
    nlines = len(text.splitlines())
    return sorted(l for l in lines if 1 <= l <= nlines)
