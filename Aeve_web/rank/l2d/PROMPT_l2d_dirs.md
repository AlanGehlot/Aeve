# L2D — directory and file judgement for 20 bug reports

You are the fast model in the first phase of a bug-localisation system.

For each bug report below, decide **where in this repository the bug most
likely lives**. You will be given nothing but the reports and the repository's
directory and file NAMES. You have not seen the source of any file and you must
not pretend to have.

## What the two answers mean, because they behave very differently

**`dirs` is a GATE.** Only files under these directories are searched at all.
A directory you leave out is a directory where the bug can never be found, no
matter how good the rest of the system is. **Getting this wrong is fatal to the
case.** Be generous rather than precise: two or three directories that might
plausibly contain it beats one confident guess.

  * `[]` (empty) is a real and correct answer meaning **"I cannot tell — search
    the whole repository."** Use it whenever the report names nothing that
    points at a component. An empty list is far better than a wrong guess.
  * `""` (empty string) as an entry means the repository ROOT — loose scripts
    sitting directly in the top folder, not everything underneath it.

**`prefer` is only a BOOST.** These file basenames get their score multiplied;
nothing is excluded by leaving a file out. A wrong entry costs a little ranking
accuracy and nothing else, so guess more freely here than in `dirs`. `[]` is
fine when nothing stands out.

## Rules

1. Judge from the report and from the names below. Nothing else.
2. Do not use a file's name as proof of what is inside it beyond what the name
   plainly says.
3. Prefer a wider `dirs` when the report is a pure symptom ("it hangs", "it
   crashes") with no component named — those reports genuinely do not say where
   they are, and pretending otherwise loses the case outright.
4. Test directories are part of the repository. Include them only if the report
   is about tests failing.

## Output

One JSON object, no prose, keyed by the report's id as a STRING:

```json
{
  "0": {"dirs": ["ludo"], "prefer": ["board.py"]},
  "1": {"dirs": [], "prefer": []}
}
```

Every id from 0 to 19 must be present.


## The 20 bug reports

**0.** the bots refuse to bring their last token home. they just circle the board forever and the game never ends

**1.** captures don't register on one particular square near the start of the loop. the other piece just sits there

**2.** a piece that just came out of the yard won't move at all until i move something else first

**3.** rolling a six does nothing but rolling anything else lets me out of base?? it's backwards

**4.** got penalised for three sixes in a row when i literally rolled 2, 3, 4. the streak rule is counting the wrong rolls

**5.** everyone gets a free extra turn unless they roll a six. inverted

**6.** it crashes the moment the game finishes, right as the last automated turn happens

**7.** picked 2 humans and 2 bots in the menu and ended up with 3 humans and 1 bot

**8.** clicking anywhere in the window counts as a move now, even empty space

**9.** crashes with an index error on basically any input file

**10.** it just hangs forever with no output, have to kill it from task manager

**11.** using a word that's a keyword in another language as a variable name errors out now. it used to be allowed

**12.** output comes out with mangled nesting -- blocks inside blocks that i never wrote

**13.** crashes right at the end of every file it reads

**14.** the autofix pass skips the very first line of the file

**15.** circular imports aren't being caught anymore, it just builds them in a random order

**16.** every variable comes out as int in the generated code no matter what type i declared

**17.** can't pick the first model in the settings list, it says invalid

**18.** inheritance is ignored -- my derived types come out with none of the parent's stuff

**19.** it always uses the wrong api provider no matter what the config says


## Directories containing source (17)

```
.
cli
codegen
codegen/reverse
corpus/HarnessTest/C-CPP-Projects-main/.github/scripts
corpus/HarnessTest/fmt-main/support
corpus/HarnessTest/json-develop/tools/amalgamate
corpus/HarnessTest/json-develop/tools/gdb_pretty_printer
corpus/HarnessTest/json-develop/tools/generate_natvis
corpus/HarnessTest/json-develop/tools/serve_header
ir
llm
llm/providers
ludo
parser
tests
utils
```

Other directories exist in the tree (219 total) but hold no
Python source: caches (`__pycache__`, `.pytest_cache`, `.aeve`, `.l2d`),
`logs`, `config`, `dsl_spec`, and data folders. They are listed here for
completeness of the picture, not as candidates.


## Every Python file (115)

```
check_grammars.py
check_tokens.py
cli/generate_prompt.py
cli/harness.py
cli/main.py
cli/pipeline.py
cli/reverse.py
cli/sandbox.py
cli/tli_app.py
codegen/__init__.py
codegen/central_review.py
codegen/central_sync.py
codegen/generator.py
codegen/indexer.py
codegen/keyword_manager.py
codegen/linter.py
codegen/local_fix_store.py
codegen/reverse/__init__.py
codegen/reverse/base.py
codegen/reverse/c_reverse.py
codegen/reverse/cpp_reverse.py
codegen/reverse/fallback.py
codegen/reverse/go_reverse.py
codegen/reverse/java_reverse.py
codegen/reverse/python_reverse.py
codegen/reverse/registry.py
codegen/reverse/rust_reverse.py
codegen/smart_patcher.py
conftest.py
corpus/HarnessTest/C-CPP-Projects-main/.github/scripts/convert_to_html_tables.py
corpus/HarnessTest/C-CPP-Projects-main/.github/scripts/update_contributors_log.py
corpus/HarnessTest/C-CPP-Projects-main/.github/scripts/update_index_md.py
corpus/HarnessTest/fmt-main/support/docopt.py
corpus/HarnessTest/fmt-main/support/printable.py
corpus/HarnessTest/fmt-main/support/release.py
corpus/HarnessTest/json-develop/tools/amalgamate/amalgamate.py
corpus/HarnessTest/json-develop/tools/gdb_pretty_printer/nlohmann-json.py
corpus/HarnessTest/json-develop/tools/generate_natvis/generate_natvis.py
corpus/HarnessTest/json-develop/tools/serve_header/serve_header.py
fix_grammars.py
generate_grammars.py
inject_keywords.py
ir/__init__.py
ir/converter.py
ir/cpp_generator.py
ir/model.py
llm/__init__.py
llm/base_provider.py
llm/config.py
llm/providers/__init__.py
llm/providers/anthropic_provider.py
llm/providers/cohere_provider.py
llm/providers/deepseek_provider.py
llm/providers/google_provider.py
llm/providers/mock_provider.py
llm/providers/openai_provider.py
ludo/ai.py
ludo/board.py
ludo/constants.py
ludo/dice.py
ludo/game.py
ludo/main.py
ludo/player.py
ludo/renderer.py
parser/__init__.py
parser/ast_nodes.py
parser/linter.py
parser/parser.py
parser/tokenizer.py
parser/tree_printer.py
patch_grammars.py
regex_test.py
run_dsl.py
scratch.py
scratch_parser.py
test_linter.py
test_parser.py
test_parser2.py
test_parser3.py
test_parser4.py
test_parser5.py
test_parser6.py
test_parser7.py
test_q.py
test_queen.py
tests/harness.py
tests/test_board.py
tests/test_c_reverse.py
tests/test_central_sync.py
tests/test_codegen.py
tests/test_cpp_reverse.py
tests/test_each_loop.py
tests/test_generator_raw.py
tests/test_go_reverse.py
tests/test_java_reverse.py
tests/test_layer4_compile_check.py
tests/test_local_fix_store.py
tests/test_parser.py
tests/test_prompt_generator.py
tests/test_pull_updates.py
tests/test_raw_block.py
tests/test_rust_reverse.py
tests/test_sandbox_security.py
tests/test_telemetry.py
tests/test_telemetry_sync.py
tests/test_tokenizer.py
tests/test_ui_behavior.py
tests/test_ui_server.py
update_flatten.py
update_grammars.py
update_rust.py
update_traits.py
update_wrappers.py
utils/__init__.py
utils/fs_security.py
```