import argparse
import time
import json
import sys
from aeve_anchor.edit_applier import apply_edit

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--file", required=True)
    parser.add_argument("--lang", required=True)
    parser.add_argument("--marker", required=True)
    parser.add_argument("--new-code-file", required=True)
    parser.add_argument("--last-known-file", required=True)
    args = parser.parse_args()
    
    with open(args.new_code_file, "r", encoding="utf-8") as f:
        new_code = f.read()
        
    with open(args.last_known_file, "r", encoding="utf-8") as f:
        last_known = f.read()
        
    # --- OLD AST MARKER LOGIC ---
    # def confirm(fuzzy_res):
    #     return fuzzy_res.score >= 0.80
    # res = apply_edit(args.file, args.lang, args.marker, new_code, last_known, confirm)
    # ----------------------------

    # --- NEW BATCHED SEARCH/REPLACE LOGIC ---
    try:
        start_time = time.perf_counter()
        import re
        
        # 1. Parse TARGET BATCHES
        batch_match = re.search(r"TARGET BATCHES?:\s*([0-9\s,]+)", new_code, re.IGNORECASE)
        if not batch_match:
            print("Status: failed")
            print("Reason: Could not find 'TARGET BATCHES: X, Y' in new code file.")
            sys.exit(1)
            
        batches = [int(b.strip()) for b in batch_match.group(1).split(",") if b.strip().isdigit()]
        
        # 2. Parse SEARCH and REPLACE blocks
        search_match = re.search(r"<<<< SEARCH\n(.*?)\n==== REPLACE\n(.*?)\n>>>>", new_code, re.DOTALL)
        if not search_match:
            print("Status: failed")
            print("Reason: Could not find valid <<<< SEARCH ==== REPLACE >>>> blocks.")
            sys.exit(1)
            
        search_text = search_match.group(1)
        replace_text = search_match.group(2)
        
        # 3. Read File
        with open(args.file, "r", encoding="utf-8", newline="") as f:
            lines = f.readlines()
            
        # 4. Isolate the target batches (Batch N = lines (N-1)*50 to N*50)
        # Note: 0-indexed for python arrays
        start_line_idx = (min(batches) - 1) * 50
        end_line_idx = max(batches) * 50
        
        target_chunk_lines = lines[start_line_idx:end_line_idx]
        target_chunk_str = "".join(target_chunk_lines)
        
        # 5. Normalize line endings to avoid \r\n vs \n mismatch failures
        original_has_crlf = "\r\n" in target_chunk_str
        target_chunk_norm = target_chunk_str.replace("\r\n", "\n")
        search_norm = search_text.replace("\r\n", "\n")
        replace_norm = replace_text.replace("\r\n", "\n")
        
        # 6. Execute String Replace
        if search_norm not in target_chunk_norm:
            print("Status: failed")
            print("Reason: SEARCH block not found exactly within the specified batches.")
            sys.exit(1)
            
        new_chunk_norm = target_chunk_norm.replace(search_norm, replace_norm, 1)
        
        if original_has_crlf:
            new_chunk_str = new_chunk_norm.replace("\n", "\r\n")
        else:
            new_chunk_str = new_chunk_norm
            
        new_chunk_lines = new_chunk_str.splitlines(keepends=True)
        
        # 6. Splice back into lines
        lines[start_line_idx:end_line_idx] = new_chunk_lines
        
        # 7. Write atomic
        with open(args.file, "w", encoding="utf-8", newline="") as f:
            f.writelines(lines)
            
        end_time = time.perf_counter()
        print(f"Time taken: {(end_time - start_time) * 1000:.2f} ms")
        print("Status: applied")
        
    except Exception as e:
        print("Status: failed")
        print(f"Reason: {str(e)}")
        sys.exit(1)

if __name__ == "__main__":
    main()
