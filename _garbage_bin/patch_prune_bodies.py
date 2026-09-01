import os
import re

def fix_prune():
    file_path = "d:/Aeve/thinking/executor.py"
    with open(file_path, "r", encoding="utf-8") as f:
        content = f.read()
        
    old_code = """        except Exception:
            # Fallback to simple lexical scanning
            matched = []
            q_lower = query.lower()
            q_parts = q_lower.split()
            for r in all_rows:
                # Rank by number of keyword matches
                score = 0
                text = (r[0] + " " + (r[6] or "")).lower()
                for part in q_parts:
                    if part in text:
                        score += 1
                if score > 0:
                    matched.append((score, r))
            matched.sort(key=lambda x: x[0], reverse=True)
            top_rows = [m[1] for m in matched[:3]]"""

    new_code = """        except Exception:
            # Robust Fallback: Scan the actual source code bodies of every function!
            matched = []
            q_lower = query.lower()
            q_parts = q_lower.split()
            
            # Read the entire file into memory once for blazing fast slicing
            try:
                with open(os.path.join(root, rel), "r", encoding="utf-8", errors="replace") as f:
                    file_lines = f.readlines()
            except Exception as e:
                return f"Failed to read {rel}: {e}"
                
            for r in all_rows:
                score = 0
                qname, path, s_line, e_line, sig, kind, doc = r
                
                # Extract the full body of the function from the file
                # s_line is 1-indexed, e_line is 1-indexed (inclusive)
                body = "".join(file_lines[s_line-1:e_line]).lower()
                
                # Check for exact multi-word phrase match first (highest priority)
                if q_lower in body:
                    score += 10
                    
                # Rank by individual keyword matches in the body
                for part in q_parts:
                    if len(part) > 3 and part in body:
                        score += 1
                        
                # Bonus for matching the actual function name or docstring
                text = (qname + " " + (doc or "")).lower()
                for part in q_parts:
                    if len(part) > 3 and part in text:
                        score += 5
                        
                if score > 0:
                    matched.append((score, r))
                    
            matched.sort(key=lambda x: x[0], reverse=True)
            top_rows = [m[1] for m in matched[:5]] # Keep top 5 sus functions"""
            
    if old_code in content:
        content = content.replace(old_code, new_code)
        with open(file_path, "w", encoding="utf-8") as f:
            f.write(content)
        print("Successfully patched aeve_prune to scan function bodies!")
    else:
        print("Could not find the target code to patch.")

if __name__ == "__main__":
    fix_prune()
