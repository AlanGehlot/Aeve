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
- **Cases are batched into one prompt.** In the clean rerun, the round-1
  answer for case 7 quoted `brainfuck.cpp` source that appeared under case 9's
  block in the same file. Not repository access -- but not that case's
  evidence either. One prompt per case removes this, and is what a real
  deployment does anyway.
- **One false confirm.** Case 17 answered `tokenizer.py` with
  `confirmed: true` and was wrong. 14 of 15 confirms were right; the
  confidence signal is good, not sound.

## Files

    thinking/filesel.py      NEW  file selection: extensions off the indexer,
                                  .gitignore, debris, vendored trees by licence
    tsgraph.py               NEW  the graph, from any tree-sitter grammar
    cpg.py                        dispatch: ast for .py, tsgraph otherwise;
                                  module-level bindings on the ast path
    c2e_web.py                    polyglot_func_map fills unattributed lines
    thinking/web_locator.py       "." means root; prefer top-2; name boost knob
    swe/scout.py                  two-step drill-down; step 2 unions step 1


---

## Clean end-to-end rerun -- 2026-09-02

Every model pass run with the repository moved out of reach (`hide.sh`), and
every answer checked against the files its own prompt actually showed
(`assemble.prompt_files`). An answer naming a file the prompt did not contain
is DISCARDED before it is scored and before it is allowed to replace an
earlier round's answer.

Four model calls, four fresh subagents: scout step 1 (folders), scout step 2
(files), the tree pass, pass 2 -- plus one escalation round for the
unconfirmed.

    scout alone, first guess          7/20   35%
    target file in the 400 pool      20/20  100%
    tree pass shortlisted it         19/20
    FILE (Hit@1)                     17/20   85%
    LINE (+-1)                       16/20   80%
    claimed confirmed                15/20, right on file 14/15
    out-of-prompt answers                 1  (discarded)

The entry rows for module-level bindings are what moved the tree pass. Before
them it shortlisted the target in 15 of 20 and lost `generate_grammars.py`
four times; a grammar table is a dict whose KEYS are its content, and once the
map printed those keys instead of a bare binding name the model could tell one
table from another. Three of those four are now correct.

Where the remaining 3 went

    16  named update_grammars.py; the bug is in fix_grammars.py -- a sibling
        script with the same shape. Not confirmed, so it is flagged.
    17  named parser/tokenizer.py; the bug is in ast_eval.cpp. Confirmed and
        wrong -- the only unsound confirm in the run.
    18  right file (ast_eval.cpp), line 65 against a target of 41.
    20  the tree pass never shortlisted generate_grammars.py, so pass 2 could
        not have it. Its answer named the right file anyway, which means it
        came from outside the prompt -- discarded.

Scoring note: the injector replaced strings, not lines, and 6 of the 20
replacements are not unique in their file. Those count as correct within +-1
of ANY occurrence, which is generous to the pipeline on cases 2, 6, 7, 9, 19
and 20.


---

## The LLM vocabulary bridge, and what the expander actually does (2026-09-02)

Two levers were run against the clean baseline, gate and scout answers held
fixed so only phase 1 changed.

### The bridge prompt was showing names a-c only

`bridge_prompt` printed `idents[:300]` of an ALPHABETICALLY SORTED list. On a
1,813-name scope that is everything up to `cdbl`. `fix_grammars` (#640),
`format` (#683), `replace` (#1354), `temp_s` (#1608) could not be named by a
model that is told to return only names appearing verbatim in the list. The
truncation was silent and is the same failure as every other one in this file:
a cap that removes the answer.

It also printed the list PER CASE. All 20 cases are one repository, so that is
34,842 names for a union of 2,254. Printing the vocabulary once at the top and
giving each case only its report and its dead words costs 8.9k tokens for all
20 instead of 112k, and `bridge_admit` still enforces per-case scope
mechanically, so nothing is lost by showing the union.

### The expander has two channels and only one is grounded

    web.whole[word]  -> IDENTIFIERS built from the word
                        error -> categorize_error, raw_error_message
                        parser -> status_parser, add_parser, init_parser
    web.bridge(word) -> a bare ENGLISH WORD the corpus happens to speak
                        string -> thread, draw, sequence, collection

The second is filtered against `vocab`/`whole`, so it never invents a word --
but it never becomes a name either. `thread` and `collection` are real tokens
here, so they land, on code the report is not about. `bridge()` is morphology +
WordNet; the docstring's "-> ConceptNet" is wrong, ConceptNet is `cn_w` and the
linker.

`expand_syn` gates the second channel: 0 off, 1 the bare word, 2 the word
spent immediately in the dictionary (`whole[synonym]` -> identifiers, the word
itself never added). Mode 2 is the linkage the web is named for; mode 1 is the
flow that skips it.

### Measured, target FILE's best rank in the local order

    baseline                 median 13.5   top-10  9/20   top-20 13/20   sum 495
    + llm bridge             median  9.5   top-10 11/20   top-20 15/20   sum 381
    + llm + full expander    median 10.5   top-10 10/20   top-20 13/20   sum 513
    + llm + idents only      median  7.0   top-10 14/20   top-20 15/20   sum 326
    + syn THROUGH the dict   median  6.5   top-10 14/20   top-20 15/20   sum 333

The full expander is WORSE THAN NO EXPANDER (11 cases worse, 5 better). Mode 2
repairs it -- 513 to 333 -- which confirms the diagnosis: the bare synonym is a
dead end because what ranks is a NAME, not a word. But against idents-only it
is 6 better, 6 worse, 8 tied. On n=20 with +-1 rank differences that is noise,
and not worth the hop.

WHERE MODE 2 SHOULD ACTUALLY PAY is the case this corpus cannot test: a report
whose words share no morphology with the code (`bot` -> `ai`, `hangs forever`
-> `eof`). Every L2D report is written in the code's own vocabulary, so channel
one already reaches everything. Retest on SWE-bench held-out.

### End to end on the best configuration

    tree pass shortlisted the target   19/20
    FILE (Hit@1)                       17/20   85%
    LINE (+-1)                         17/20   85%
    confirmed                          16/20, right on file 15/16

against 17/20 and 16/20 for the clean baseline. Case 18 moved from line 65 to
41, which is exact. The three losses are unchanged: 16 names a sibling script,
17 is the one unsound confirm, 20 was never shortlisted by the tree pass.

### NOT ONE MODULE, AND THE LIVE VERSION IS A MONKEYPATCH

    c2e_web.py:1031   self.whole[pcs].add(tok)   word -> identifier table
    c2e_web.py:1225   Web.bridge()               morphology + WordNet
    c2e_web.py:2033   Web.land_english()         where terms land
    c2e_web.py:2966   english_words()            the query split
    web_locator.py:198  _expand_terms()          a STUB returning its input
    rig.py:95           expand_terms()           the REAL implementation
    rig.py:156          WL._expand_terms = ...   installed at import time

Anything importing `web_locator` without importing `rig` silently gets the
no-op. Same class as the stale `c2e_web.py` that shadowed the patched module.
This should be one module `web_locator` imports outright.

### Scout: the drill-down is not worth it on a small repo

    127 source files
      step 1 folder tree            57 tok   call 1
      step 2 files in those dirs   424 tok   call 2
      FULL listing, one shot       552 tok   ONE call

Step 1 picked `./` in 20 of 20 cases; step 2 then dropped it in 6 (cases 1, 2,
4, 5, 15, 20), and all 20 targets are root-level -- only the union rule saves
them.

THE ROOT BUG IS MITIGATED, NOT FIXED. The union is a safety net over a chooser
that is still wrong in nearly a third of cases. Below a file-count threshold
the drill-down should collapse to one listing; not implemented.
