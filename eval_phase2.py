import sys
import json
import time
import os
import asyncio

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from thinking.web_locator import _web, _expand_terms
import c2e_web as W
import code2english as c2e

def evaluate_phase2(root, cases_file):
    with open(cases_file, "r", encoding="utf-8") as f:
        cases = json.load(f)
        
    web = _web(root)
    
    total_lines = 0
    bugs_caught_in_lines = 0
    total_functions = 0
    bugs_caught_in_funcs = 0
    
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
        total_lines += len(hits)
        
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
        if caught_in_lines:
            bugs_caught_in_lines += 1
            
        funcs = {}
        for sc, _w, _odd, _why, fi, li, _nh in hits:
            fn = web.func_of(fi).get(li, "")
            if not fn:
                continue
            rel = os.path.relpath(web.files[fi], root).replace(os.sep, "/")
            e = funcs.setdefault(f"{rel}::{fn}",
                                 {"fi": fi, "path": web.files[fi], "rel": rel,
                                  "name": fn, "score": 0.0, "lines": []})
            e["score"] += sc
            e["lines"].append(li)
            
        total_functions += len(funcs)
        
        target_fn = case["qname"].split(".")[-1]
        caught_in_funcs = False
        for k, v in funcs.items():
            if v["rel"] == target_rel and v["name"] == target_fn:
                caught_in_funcs = True
                break
        if caught_in_funcs:
            bugs_caught_in_funcs += 1
            
    print(f"Total Lines Generated: {total_lines}")
    print(f"Bugs Caught in those Lines: {bugs_caught_in_lines} / {len(cases)}")
    print(f"Total Functions Extracted: {total_functions}")
    print(f"Bugs Caught in Functions: {bugs_caught_in_funcs} / {len(cases)}")

if __name__ == "__main__":
    evaluate_phase2("d:/ha_core", "cases.json")
