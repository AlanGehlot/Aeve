import os
import sys
sys.path.insert(0, 'd:/Aeve')
from aeve_graph.extract import extract_file

def run_isolated_test():
    test_file = "d:/Aeve/edge_case_test.py"
    query = "state tax multiplier"
    
    print(f"--- 1. Parsing massive 10,000 line file with Tree-sitter Tags (No Git/SQL deps) ---")
    
    # extract_file(path, source=None) -> (lang, file_hash, nlines, list_of_nodes, list_of_relations)
    _, _, _, nodes, _ = extract_file(test_file)
    
    print(f"Extracted {len(nodes)} top-level symbols (functions/classes) from the file.")
    
    print(f"\\n--- 2. Pruning symbols completely unrelated to '{query}' ---")
    q_parts = query.lower().split()
    matched = []
    
    with open(test_file, "r", encoding="utf-8") as f:
        lines = f.readlines()
        
    for n in nodes:
        qname = n.get("name", "")
        s_line = n.get("start_line", 0) + 1 # 1-indexed for lines
        e_line = n.get("end_line", 0) + 1
        doc = n.get("doc", "")
        
        score = 0
        body = "".join(lines[s_line-1:e_line]).lower()
        
        # Exact match in body gets massive priority
        if query.lower() in body:
            score += 10
            
        # Partial keyword matches in body
        for part in q_parts:
            if len(part) > 3 and part in body:
                score += 1
                
        # Keyword matches in name or docstring
        text = (qname + " " + (doc or "")).lower()
        for part in q_parts:
            if len(part) > 3 and part in text:
                score += 5
                
        if score > 0:
            matched.append((score, n))
            
    matched.sort(key=lambda x: x[0], reverse=True)
    top_sus = [m[1] for m in matched[:3]]
    
    print(f"Pruned out {len(nodes) - len(matched)} completely irrelevant functions.")
    print(f"Found {len(top_sus)} suspicious functions.")
    
    for idx, sus in enumerate(top_sus):
        qname = sus.get("name")
        s_line = sus.get("start_line", 0) + 1
        e_line = sus.get("end_line", 0) + 1
        print(f"\\n[SUSPICIOUS BLOCK {idx+1}] {qname} (Lines {s_line}-{e_line})")
        body = "".join(lines[s_line-1:e_line])
        print(body.strip())

if __name__ == "__main__":
    run_isolated_test()
