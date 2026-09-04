"""The 20 bugs planted in L2D. THIS FILE IS THE GOLD SOURCE OF TRUTH.

Already applied to D:\\L2D. Re-running is idempotent-ish: each entry looks for
`search` and writes `replace`, so a second run finds nothing and reports
"Failed" for every bug -- that means they are already injected, not that it
broke. `.bak` files hold the originals.

To score, do not read this file into any prompt. Use `regen_key.py`, which
derives file+line from it against the tree on disk.
"""
import os, shutil
BUGS = [
    {"id": 1, "file": "fix_grammars.py", "search": "temp_s.replace('___PLACEHOLDER___', p, 1)", "replace": "temp_s.replace('___PLACEHOLDER___', p)"},
    {"id": 2, "file": "generate_grammars.py", "search": "'_B': 'bool'", "replace": "'_B': 'int'"},
    {"id": 3, "file": "ast_eval.cpp", "search": "if ((c == 32)) {", "replace": "if ((c == 9)) {"},
    {"id": 4, "file": "generate_grammars.py", "search": "'for_each': 'for {var} in {collection}:\\n{body}'", "replace": "'for_each': 'for {var} in {collection}\\n{body}'"},
    {"id": 5, "file": "fix_grammars.py", "search": "elif isinstance(obj, str):", "replace": "elif isinstance(obj, list):"},
    {"id": 6, "file": "brainfuck.cpp", "search": "if ((c == 91)) {", "replace": "if ((c == 93)) {"},
    {"id": 7, "file": "brainfuck.cpp", "search": "next_depth = (depth + 1);", "replace": "next_depth = (depth + 0);"},
    {"id": 8, "file": "flat.cpp", "search": "float weight;", "replace": "int weight;"},
    {"id": 9, "file": "faang.cpp", "search": "case OpCode.ADD:", "replace": "case OpCode.SUB:"},
    {"id": 10, "file": "faang.cpp", "search": "while ((i < 3)) {", "replace": "while ((i <= 3)) {"},
    {"id": 11, "file": "check_tokens.py", "search": r"r'self\.(?:expect|at)\(\"(.*?)\"\)'", "replace": r"r'self\.expect\(\"(.*?)\"\)'"},
    {"id": 12, "file": "patch_grammars.py", "search": "content = content.replace(match.group(0), replacement)", "replace": "content = content.replace(match.group(1), replacement)"},
    {"id": 13, "file": "check_tokens.py", "search": "if f'\"{t}\"' not in tokenizer_text and t != 'EOF':", "replace": "if f'\"{t}\"' in tokenizer_text and t != 'EOF':"},
    {"id": 14, "file": "patch_grammars.py", "search": "new_keys.append(f'    \\'{k}\\': {repr(v)}')", "replace": "new_keys.append(f'    \\'{k}\\': {v}')"},
    {"id": 15, "file": "generate_grammars.py", "search": "'if_stmt': 'if {condition}:\\n{body}'", "replace": "'if_stmt': 'if {condition}\\n{body}'"},
    {"id": 16, "file": "fix_grammars.py", "search": "if not fn.endswith('.grammar'): continue", "replace": "if not fn.endswith('.json'): continue"},
    {"id": 17, "file": "ast_eval.cpp", "search": "int str_len = 0;", "replace": "int str_len = 1;"},
    {"id": 18, "file": "ast_eval.cpp", "search": "float curr_val = 0.0;", "replace": "int curr_val = 0;"},
    {"id": 19, "file": "brainfuck.cpp", "search": "if ((next_depth == 0)) {", "replace": "if ((next_depth == 1)) {"},
    {"id": 20, "file": "generate_grammars.py", "search": "'return_stmt': 'return {value}'", "replace": "'return_stmt': 'return'"}
]
print("Injecting 20 bugs into D:\\L2D...")
for b in BUGS:
    fp = os.path.join("D:\\L2D", b["file"])
    if not os.path.exists(fp):
        print("File missing: " + fp)
        continue
    bak = fp + ".bak"
    if not os.path.exists(bak):
        shutil.copy(fp, bak)
    with open(fp, "r", encoding="utf-8") as f:
        c = f.read()
    if b["search"] in c:
        c = c.replace(b["search"], b["replace"])
        with open(fp, "w", encoding="utf-8") as f:
            f.write(c)
        print("Injected bug " + str(b["id"]) + " into " + b["file"])
    else:
        print("Failed bug " + str(b["id"]) + " in " + b["file"])