import os
import sys
import random
import asyncio
import re

sys.path.insert(0, r"d:\Aeve")
from thinking.executor import _execute_aeve_read, _execute_aeve_edit
from aeve_anchor.symbol_table import SymbolTable

async def run_stress_test():
    repo_path = r"d:\Aeve\bench_repos\django_stress_test"
    
    # 1. Find 1000 python files
    target_files = []
    for dirpath, _, filenames in os.walk(repo_path):
        for f in filenames:
            if f.endswith(".py"):
                full_path = os.path.join(dirpath, f)
                target_files.append(full_path)
                if len(target_files) >= 30:
                    break
        if len(target_files) >= 30:
            break
            
    print(f"Found {len(target_files)} files to test.", flush=True)
    
    success_count = 0
    fail_count = 0
    read_fail = 0
    
    with open("stress_30_log.txt", "w", encoding="utf-8") as log:
        for filepath in target_files:
            try:
                # Parse symbol table to find a valid marker
                with open(filepath, 'r', encoding='utf-8') as f:
                    source = f.read()
                
                if len(source.strip()) == 0:
                    continue
                    
                table = SymbolTable(source, "python")
                symbols = list(table.all_markers().values())
                if not symbols:
                    continue
                    
                # Pick a random function or class
                funcs = [s for s in symbols if s.kind in ("function", "method")]
                if not funcs:
                    funcs = symbols
                
                target_symbol = random.choice(funcs)
                marker = target_symbol.qname
                
                # 2. Call aeve_read
                read_args = {"file": filepath, "lang": "python", "marker": marker}
                read_result = await _execute_aeve_read(read_args)
                
                if "Error" in read_result:
                    log.write(f"READ_FAIL | {filepath} | {marker} | {read_result[:100]}\n")
                    fail_count += 1
                    read_fail += 1
                    continue
                    
                # 3. Extract the TARGET FUNCTIONS body to construct an edit
                if "=== TARGET FUNCTIONS (FULL BODY) ===" not in read_result:
                    continue
                    
                body_section = read_result.split("=== TARGET FUNCTIONS (FULL BODY) ===")[-1]
                
                batch_match = re.search(r"\[batch([\d\-]+).*?\]", body_section)
                if not batch_match:
                    continue
                    
                batch_str = batch_match.group(1)
                if "-" in batch_str:
                    start_b, end_b = map(int, batch_str.split("-"))
                    batches = list(range(start_b, end_b + 1))
                else:
                    batches = [int(batch_str)]
                    
                # Extract some lines to edit
                lines = body_section.split("\n")
                code_lines = [i for i, l in enumerate(lines) if l.strip() and not l.startswith("[batch") and i > 2]
                if len(code_lines) < 2:
                    continue
                    
                idx = code_lines[len(code_lines) // 2] # pick a line in the middle
                if idx + 1 >= len(lines):
                    continue
                    
                search_block = lines[idx] + "\n" + lines[idx+1] + "\n"
                indent = lines[idx][:len(lines[idx]) - len(lines[idx].lstrip())]
                replace_block = lines[idx] + "\n" + indent + "print('STRESS 1000')\n" + lines[idx+1] + "\n"
                
                # 4. Call aeve_edit
                edit_args = {
                    "file": filepath,
                    "batches": batches,
                    "search_block": search_block,
                    "replace_block": replace_block
                }
                edit_result = await _execute_aeve_edit(edit_args)
                
                if "Applied guarded edit" in edit_result:
                    success_count += 1
                    log.write(f"SUCCESS | {filepath} | {marker}\n")
                else:
                    fail_count += 1
                    log.write(f"EDIT_FAIL | {filepath} | {marker} | {edit_result.replace(chr(10), ' ')[:200]}\n")
                log.flush()
                print(f"Processed {success_count + fail_count}/1000", flush=True)
                    
            except Exception as e:
                fail_count += 1
                log.write(f"EXCEPTION | {filepath} | {str(e)}\n")
                
    print(f"Test complete. Success: {success_count}, Failed: {fail_count} (Read fails: {read_fail})")
    if (success_count + fail_count) > 0:
        print(f"Error Rate: {(fail_count / (success_count + fail_count) * 100):.2f}%")

if __name__ == "__main__":
    asyncio.run(run_stress_test())
