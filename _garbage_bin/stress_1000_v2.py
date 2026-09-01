import os
import sys
import random
import asyncio
import re

sys.path.insert(0, r"d:\Aeve")

# 1. Disable Git checkpoints to prevent lock collisions when editing 1000 files in a few seconds
from config import DEFAULT_CONFIG
DEFAULT_CONFIG.checkpoints = False

from thinking.executor import _execute_aeve_read, _execute_aeve_edit
from aeve_anchor.symbol_table import SymbolTable
import logging
logging.getLogger("aeve_anchor.markers").setLevel(logging.ERROR)

async def run_stress_test():
    repo_path = r"d:\Aeve\bench_repos\django_stress_test"
    
    target_files = []
    for dirpath, _, filenames in os.walk(repo_path):
        for f in filenames:
            if f.endswith(".py"):
                full_path = os.path.join(dirpath, f)
                try:
                    with open(full_path, 'r', encoding='utf-8') as file:
                        # 2. Only target files > 150 lines to guarantee aeve_read triggers AST logic
                        if len(file.readlines()) > 150:
                            target_files.append(full_path)
                            if len(target_files) >= 1000:
                                break
                except Exception:
                    pass
        if len(target_files) >= 1000:
            break
            
    print(f"Found {len(target_files)} large files to test.", flush=True)
    
    success_count = 0
    fail_count = 0
    read_fail = 0
    
    with open("stress_1000_v2_log.txt", "w", encoding="utf-8") as log:
        for filepath in target_files:
            try:
                with open(filepath, 'r', encoding='utf-8') as f:
                    source = f.read()
                
                table = SymbolTable(source, "python")
                symbols = list(table.all_markers().values())
                if not symbols:
                    continue
                    
                target_symbol = random.choice(symbols)
                marker = target_symbol.qualified_name
                
                read_args = {"file": filepath, "lang": "python", "marker": marker}
                read_result = await _execute_aeve_read(read_args)
                
                if "Error" in read_result or "=== TARGET FUNCTIONS (FULL BODY) ===" not in read_result:
                    log.write(f"READ_FAIL | {filepath} | {marker}\n")
                    read_fail += 1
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
                    
                # 3. Extract exact lines to prevent Ambiguity Guard fails due to trailing whitespaces
                raw_lines = body_section.splitlines(keepends=True)
                valid_indices = [i for i, l in enumerate(raw_lines) if l.strip() and not l.startswith("[batch") and i > 2]
                
                if len(valid_indices) < 2:
                    continue
                    
                idx = valid_indices[len(valid_indices) // 2]
                if idx + 1 >= len(raw_lines):
                    continue
                    
                search_block = raw_lines[idx] + raw_lines[idx+1]
                
                indent = len(raw_lines[idx]) - len(raw_lines[idx].lstrip())
                indent_str = " " * indent
                replace_block = raw_lines[idx] + f"{indent_str}print('STRESS 1000 REAL')\n" + raw_lines[idx+1]
                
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
                    
            except Exception as e:
                fail_count += 1
                log.write(f"EXCEPTION | {filepath} | {str(e)}\n")
                
            log.flush()
            processed = success_count + fail_count + read_fail
            if processed % 10 == 0:
                print(f"Processed {processed}/{len(target_files)} files...", flush=True)
                
    print(f"Test complete. Success: {success_count}, Edit Failed: {fail_count} (Read skipped: {read_fail})", flush=True)
    if (success_count + fail_count) > 0:
        print(f"Real Error Rate: {(fail_count / (success_count + fail_count) * 100):.2f}%", flush=True)

if __name__ == "__main__":
    asyncio.run(run_stress_test())
