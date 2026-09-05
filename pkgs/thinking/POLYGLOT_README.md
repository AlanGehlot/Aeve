# Polyglot + non-function code — what broke, what fixed it

Written 2026-09-02, after a blind run on 20 bugs injected into a private
repository (L2D). Everything here was invisible on SWE-bench and only surfaced
on real code. Read this before touching `tsgraph.py`, `filesel.py`,
`c2e_web.polyglot_func_map` or the `dirs` gate.

## The headline

    target file present in the retrieved pool, 20 private-code bugs

      3/20   as the pipeline stood after the SWE-bench work
      6/20   + the `dirs` root fix
     11/20   + the tree-sitter graph
     13/20   + module-level bindings as scopes
     20/20   + the scout gate union

Four independent bugs. None of them could have been found on SWE-bench.

---

## 1. The `dirs` gate did not understand "."

`web_locator.candidate_functions` treats the repository root as the EMPTY
STRING. A model asked to name folders writes `"."`, and `".".strip("/")` is
still `"."` — so the gate looked for a directory literally named `.` and kept
NOTHING.

    dirs=['.']   ->  pref=('.',)   fix_grammars.py kept=False
    dirs=['']    ->  pref=('',)    fix_grammars.py kept=True

Every one of the 20 targets is a root-level file, so the gate discarded the
answer in every case where the scout answered correctly.

**Invisible on SWE-bench** because django, sympy, matplotlib and the rest keep
all source under a package directory. Nothing sits at the repository root
there, so no chooser ever answered ".".

Fixed: `_ROOT = {"", ".", "./", "root", "<root>", "/"}` normalised to `""`.

## 2. Everything that understood structure was Python-only

The retrieval half was polyglot and the reasoning half was not — the worse
arrangement, because a C++ file could win its way into the shortlist and then
be shown to the model as a bare name.

| stage | was | now |
|---|---|---|
| file discovery | `.py` only | `filesel`, 19 extensions read off the indexer |
| corpus + dictionary | polyglot already | unchanged |
| line -> function | `.scm` query, silent gaps | `tsgraph` fills what the query misses |
| decisions / vars / mutates / class | `ast`, Python only | `tsgraph`, any grammar |
| linker, vocab, prose | `ast`, Python only | still Python only (ranking contributors) |

Measured on one C++ file the corpus indexed fine: `cpg.decisions(flat.cpp)`
returned 0 functions, 0 decisions, 0 vars, 0 mutates.

### Why not the `.scm` files

They were the obvious route and they are the reason this was invisible.
`cpp/locals.scm` captures

    (field_declaration declarator: (function_declarator (field_identifier)))

— a method DECLARATION. It says nothing about a `function_definition` with a
body inside a `struct`, which is how the C++ in that repo is written:

    brainfuck.cpp    0/189 lines attributed to any function
    ast_eval.cpp     0/262
    regex.cpp        0/279

The indentation fallback also returns nothing, because brace languages are not
indented into blocks. A file with no attributed lines produces no candidate
functions at all — the bug in it is not ranked badly, it cannot be found.

### What replaced it: ask the grammar

`tsgraph.kinds_for(lang)` reads the grammar's OWN node kinds
(`node_kind_for_id` over `node_kind_count`, named kinds only) and derives the
function / class / decision sets from the words a grammar author uses. Ruby
exposes 265 named kinds. Nothing is typed in.

The first version listed node types by hand and was C/Java/JS-shaped:

    rust   `if_expression`, not `if_statement`   -> 0 decisions
    ruby   `method`, not `function_definition`   -> nothing at all
    php    missed entirely

Measured after, one small file per language:

    OK    go java php ruby rust typescript c csharp dart haskell
          julia kotlin lua scala bash swift          16/18
    MISS  elixir  (`def` is a macro `call`)
          zig     (`FnProto`, non-standard naming)

Three sub-bugs surfaced on the way, each of which had produced silence:

- `module` was classified as a class (Python's root node contains the word), so
  the file root claimed every line and the name fallback christened the file
  after its first import.
- The name extractor only knew enumerated token types. PHP's node is `name`;
  Kotlin and Julia have no `name` field at all. Fixed by taking the first
  identifier-like LEAF on the definition's own first line.
- `fallback or _tree_walk()` never fired: the indentation map returns one entry
  per non-blank line, all of them `""` for a brace language, and **a dict of
  empty strings is truthy**. The test has to be "did it attribute a line".

## 3. Code that is not inside a function was unreachable

The pipeline's atomic unit is the function. Measured on the private repo:

    generate_grammars.py   417 lines, ZERO `def` — a module-level dict of
                           code templates. Four planted bugs live in it.
    check_tokens.py         14 lines, ZERO `def` — a top-level script.
                           Two planted bugs.

Six of twenty bugs were in files the indexer represented as nothing.

A module-level `name = {...}` binds a name to a body, which is what a
definition is. So a top-level binding now opens a scope named after what it
binds, and whatever is left over becomes `<module>`:

    generate_grammars.py  ->  python_grammar, c_grammar, go_grammar,
                              java_grammar, html_grammar, css_grammar, <module>
    check_tokens.py       ->  tokens_expected, <module>

Implemented on BOTH paths — `tsgraph` for every language, and the `ast` visitor
for Python — because `func_of` and `cpg.decisions` must agree on scope names or
the model gets a candidate the graph cannot describe.

`polyglot_func_map` FILLS rather than replaces: every attribution the existing
query or indentation walk makes is kept unchanged (the Python path is validated
and must not move), and only lines it left empty are named by the tree walk.
All files now reach 100% line attribution.

**And SWE-bench could never have shown this**: `swe_prep.py` builds the case
list by finding the enclosing function of each patch and DROPS any instance
with no enclosing pre-image function. The benchmark removed exactly this
failure mode before we ever saw it.

## 4. The scout's step 2 could narrow the gate below step 1

Step one sees the whole package tree and answers generously. Step two sees only
the files inside the folders step one chose — and was free to re-answer `dirs`
from that narrower view.

    step 1 kept the repository root   20/20
    step 2 dropped it                  7/20

and all 7 of those targets were root-level files. After the other three fixes,
those 7 were the ONLY remaining retrieval failures.

A stage that can only see a subset must not overrule the stage that saw
everything. The gate is now the UNION of step 1 and step 2.

---

## What is NOT fixed

- **`linker`, `vocab`, `prose` remain Python-only** (`ast`). They contribute to
  ranking, not to whether a candidate exists, so a non-Python candidate is
  reachable but ranked with less evidence.
- **Elixir and Zig** produce no graph.
- **The extension -> language map in `tsgraph.EXT2LANG` is still hardcoded.**
  It is data, not logic, and should be read from `auto_lang_map.json`.
- **`mutates` outside Python** relies on field/subscript writes to names
  declared at class level. There is no `self` convention to lean on, so it is
  weaker than the Python path.
- **These numbers are retrieval presence, not accuracy.** The model passes have
  NOT been re-run end to end since these fixes.

## Files

    thinking/filesel.py      NEW  file selection: extensions off the indexer,
                                  .gitignore, debris, vendored trees by licence
    tsgraph.py               NEW  the graph, from any tree-sitter grammar
    cpg.py                        dispatch: ast for .py, tsgraph otherwise;
                                  module-level bindings on the ast path
    c2e_web.py                    polyglot_func_map fills unattributed lines
    thinking/web_locator.py       "." means root; prefer top-2; name boost knob
    swe/scout.py                  two-step drill-down; step 2 unions step 1
