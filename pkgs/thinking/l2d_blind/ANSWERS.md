# L2D blind run — answers committed before seeing the key

Two independent arms on the same 20 reports.

| # | scout (filename only, 2.6k tok) | full pipeline: file:line | confirmed |
|---|---|---|---|
| 1 | `generator.py` | `fix_grammars.py:9` | YES |
| 2 | `generator.py` | `codegen/generator.py:132` | YES |
| 3 | `tokenizer.py` | `parser/tokenizer.py:904` | no |
| 4 | `generator.py` | `codegen/generator.py:993` | no |
| 5 | `generator.py` | `fix_grammars.py:16` | YES |
| 6 | `brainfuck.cpp` | `parser/parser.py:53` | YES |
| 7 | `regex.cpp` | `regex_test.py:1` | no |
| 8 | `check_tokens.py` | `parser/linter.py:14` | YES |
| 9 | `patch_grammars.py` | `patch_grammars.py:18` | no |
| 10 | `flat.cpp` | `ir/converter.py:43` | no |
| 11 | `faang.cpp` | `run_dsl.py:20` | no |
| 12 | `generator.py` | `codegen/reverse/c_reverse.py:206` | no |
| 13 | `ast_eval.cpp` | `parser/parser.py:855` | no |
| 14 | `brainfuck.cpp` | `parser/parser.py:46` | YES |
| 15 | `reverse.py` | `codegen/reverse/cpp_reverse.py:18` | no |
| 16 | `regex.cpp` | `regex_test.py:1` | no |
| 17 | `check_tokens.py` | `fix_grammars.py:17` | no |
| 18 | `patch_grammars.py` | `codegen/local_fix_store.py:23` | no |
| 19 | `ast_eval.cpp` | `parser/tokenizer.py:932` | no |
| 20 | `generator.py` | `codegen/generator.py:1030` | no |

## Pipeline reasoning, per case

**1.** when i use multiple curly braces in a string it just copies the first variable name into all of them, the formatter is completely broken

- function: `codegen/generator.py::_gen_expr`
- line: `fix_grammars.py:9`
- confirmed: True
- why: fix_string() masks every placeholder with the same sentinel '___PLACEHOLDER___', then restores them with str.replace() which has no count argument. Su

**2.** the generated python code is typing all my boolean flags as integers and it's breaking my strict type checker

- function: `codegen/generator.py::_resolve_type`
- line: `codegen/generator.py:132`
- confirmed: True
- why: _generate_internal resolves the declared suffix into type_str on line 131, then line 132 throws it away: 'if type_str != "auto": type_str = "int"'. An

**3.** it crashes with a syntax error if i accidentally put a space between two numbers, but works fine if i delete the space

- function: `parser/tokenizer.py::_tokenize_content`
- line: `parser/tokenizer.py:904`
- confirmed: False
- why: The scan loop is bounded with 'while i <= length' and immediately does content[i]. When the scanner reaches the end of the line i == length and conten

**4.** the python loops it spits out are missing the colon at the end of the line so they dont even compile

- function: `codegen/generator.py::_gen_for_range`
- line: `codegen/generator.py:993`
- confirmed: False
- why: Loop text comes entirely from the grammar templates: _gen_for_range formats templates['for_range'] and _gen_for_each formats templates['for_each'], wi

**5.** strings aren't getting processed at all anymore, they just come out raw with the placeholder brackets still attached

- function: `codegen/generator.py::_gen_expr`
- line: `fix_grammars.py:16`
- confirmed: True
- why: process() recurses into dicts, but the second branch tests 'isinstance(obj, list)' where it must test 'isinstance(obj, str)'. Grammar template values 

**6.** the loop instruction completely hangs the interpreter instead of jumping over the block when the cell is zero

- function: `parser/parser.py::_parse_block`
- line: `parser/parser.py:53`
- confirmed: True
- why: advance() has an inverted guard: it increments self.pos only when the token IS 'EOF', so consuming any ordinary token leaves the position unchanged. S

**7.** the regex matcher fails on basic wildcards, it's like the empty transitions just get dropped

- function: `regex_test.py::AddCurrState`
- line: `regex_test.py:1`
- confirmed: False
- why: Cannot verify: the shortlist for this case names regex_test.py functions (AddCurrState, AddNextState, Step, Patch, CompileRegex, ...) but no source li

**8.** the token verifier is silently ignoring missing keywords, it says everything is fine but the parser crashed on a missing quote

- function: `parser/linter.py::lint_and_autofix`
- line: `parser/linter.py:14`
- confirmed: True
- why: lint_and_autofix tokenizes inside a bare 'try/except Exception' and, on any tokenizer failure, returns (source, None) - a None warning means 'nothing 

**9.** running the patch script corrupts the python file, it generates a syntax error because it forgets the comma between dictionary items

- function: `codegen/smart_patcher.py::apply_patches`
- line: `patch_grammars.py:18`
- confirmed: False
- why: inject() builds 'replacement' from group(1)+dict_content+',\n'+new keys+group(3) - i.e. the full matched dict - but then substitutes only group(1) ('N

**10.** flattening a nested array gives an out of bounds error if the inner array is completely empty

- function: `ir/converter.py::_legacy_items`
- line: `ir/converter.py:43`
- confirmed: False
- why: The relationship guard is inverted: 'if field.name != "inherits" and raw' fires for every non-empty field instead of only for 'inherits', so the first

**11.** the sorting algorithm is unstable, equal elements keep swapping places randomly in the output

- function: `end_test.cpp::GetMinNode`
- line: `run_dsl.py:20`
- confirmed: False
- why: Cannot verify, and I do not believe the answer is in the shortlist. The reported symptom (unstable sort / equal elements swapping) belongs to the C++ 

**12.** function parameters are generating without any type hints in the python output, even though i explicitly specified them

- function: `codegen/generator.py::_gen_fn`
- line: `codegen/reverse/c_reverse.py:206`
- confirmed: False
- why: _parse_params keeps only the trailing identifier of each C parameter ('param_names.append(m.group(1))') and discards the declared type. The DSL encode

**13.** if the right side of a math expression evaluates to zero the whole program hard crashes with a floating point exception instead of a normal error

- function: `parser/parser.py::_parse_term`
- line: `parser/parser.py:855`
- confirmed: False
- why: _parse_term accepts SLASH/PERCENT and builds a BinOp with no zero check anywhere on the path, and nothing downstream in the shown code guards or folds

**14.** moving the tape pointer left at the start of the program corrupts memory instead of throwing a bounds error

- function: `parser/parser.py::peek`
- line: `parser/parser.py:46`
- confirmed: True
- why: peek() bounds-checks only the upper end, and does it with '<=' : 'if self.pos + offset <= len(self.tokens)'. Substituting the report - looking left at

**15.** the script refuses to process any files if the extension is uppercase, it just skips them entirely like the folder is empty

- function: `codegen/reverse/registry.py::get_compiler`
- line: `codegen/reverse/cpp_reverse.py:18`
- confirmed: False
- why: can_handle matches extensions case-sensitively - 'filename.endswith((".cpp", ".cc", ".cxx", ".h", ".hpp"))' - and every sibling compiler does the same

**16.** the wildcard dot operator matches everything except when the text has a line break, then it stops completely

- function: `regex_test.py::ParsePrimary`
- line: `regex_test.py:1`
- confirmed: False
- why: Cannot verify: the shortlist names only regex_test.py functions (Step, RunRegexMatch, CompileRegex, ParsePrimary, Patch, ...) and the prompt contains 

**17.** the verifier script crashes trying to parse raw newline characters from the parser file

- function: `fix_grammars.py::fix_string`
- line: `fix_grammars.py:17`
- confirmed: False
- why: process() sends the container itself into fix_string when a value is a list ('elif isinstance(obj, list): return fix_string(obj)'), and fix_string sta

**18.** every time i run the patch script it deletes all the existing rules and only keeps the new ones

- function: `codegen/smart_patcher.py::apply_patches`
- line: `codegen/local_fix_store.py:23`
- confirmed: False
- why: _save_store opens the store with mode 'w' and json.dumps whatever dict it is handed, so the file is a full replacement, not a merge - whatever the cal

**19.** trying to do a remainder calculation just says unknown operator and fails

- function: `parser/tokenizer.py::_tokenize_content`
- line: `parser/tokenizer.py:932`
- confirmed: False
- why: '%' can only become a token at line 932, 'if ch in self.ONE_CHAR_OPS' - the two-char table is checked first and neither table is visible. The parser i

**20.** functions are just outputting the variable name at the end instead of actually returning it, so they all return None

- function: `codegen/generator.py::_gen_return`
- line: `codegen/generator.py:1030`
- confirmed: False
- why: The whole return statement text comes from the grammar: _gen_return formats templates['return_stmt'] with the expression as 'value' and adds no keywor

