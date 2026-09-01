import sys
import json
import os
import code2english as c2e
import c2e_web as W
from thinking.web_locator import _web, _expand_terms

def find_missed(root, cases_file):
    with open(cases_file, "r", encoding="utf-8") as f:
        cases = json.load(f)
        
    web = _web(root)
    
    path_words = set()
    for fi, path in enumerate(web.files):
        rel = os.path.relpath(path, root)
        parts = rel.replace("\\", "/").split("/")
        for p in parts:
            name = os.path.splitext(p)[0]
            for w in c2e.split_identifier(name).split():
                if len(w) >= 3 and w.isalpha():
                    path_words.add(w.lower())
    
    for case in cases:
        sym = case.get("symptoms", {}).get("vague", case.get("symptom"))
        sym_words = W.english_words(sym)
        extra_terms = list(set(sym_words) & path_words)
        words, added = _expand_terms(sym_words, web, extra_terms)
        
        only, named = web.scope_of(W.english_words(sym), symptom=sym)
        landed = web.land_english(words, only=only or None, hop=0.5)
        
        hits = web.compose(landed, only=only or None, n=10 ** 7, run=8, min_hit=1)
        
        target_fi = -1
        target_rel = case["file"].replace("\\", "/")
        for fi, path in enumerate(web.files):
            if os.path.relpath(path, root).replace("\\", "/") == target_rel:
                target_fi = fi
                break
                
        target_li = int(case["line"]) - 1
        
        caught_in_lines = False
        for sc, _w, _odd, _why, fi, li, _nh in hits:
            if fi == target_fi and abs(li - target_li) <= 5: 
                caught_in_lines = True
                break
                
        if not caught_in_lines:
            print("MISSED CASE:")
            print("Bug Kind:", case.get("kind"))
            print("File:", case["file"])
            print("Function:", case.get("qname"))
            print("Line:", case["line"])
            print("Symptom (vague):", sym)
            print("Words in prompt:", sym_words)
            print("Expanded words landed:", words)
            print("Scope files count:", len(only) if only else "All files")
            
            # Let's see the tokenized line in the index
            line_tokens = None
            for fi, li, seq in web.lines:
                if fi == target_fi and li == target_li:
                    line_tokens = seq
                    break
            
            print("Tokens on true line:", line_tokens)
            
            # Let's check why it wasn't hit
            hit_tokens = [t for t in (line_tokens or []) if t in landed]
            print("Tokens intersecting with landed:", hit_tokens)

if __name__ == "__main__":
    find_missed("d:/ha_core", "cases.json")
