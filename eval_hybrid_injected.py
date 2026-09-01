import os
import sys
import json
import asyncio

sys.path.insert(0, 'd:/Aeve')
import code2english as c2e
from thinking.web_locator import candidate_functions, _web
import c2e_web

try:
    import nltk
    from nltk.corpus import wordnet as wn
except ImportError:
    wn = None

def structural_intent_score(symptom: str, english_text: str) -> float:
    score = 0.0
    eng_lower = english_text.lower()
    sym_lower = symptom.lower()
    
    if any(w in sym_lower for w in ["off", "disabled", "never", "fails"]):
        if "return false" in eng_lower:
            score += 10.0
    
    if any(w in sym_lower for w in ["on", "enabled", "always", "true"]):
        if "return true" in eng_lower:
            score += 10.0
            
    sym_words = set(c2e_web.W.english_words(symptom))
    eng_words = set(c2e_web.W.english_words(english_text))
    
    overlap = sym_words.intersection(eng_words)
    score += len(overlap) * 1.0
    return score

async def eval_hybrid():
    cases = json.load(open('cases.json'))
    root = 'd:/ha_core'
    web = _web(root)
    
    print(f"Testing {len(cases)} cases with forceful bug injection...")
    
    for case in cases[:5]: # just run 5 for speed
        symptom = case['symptom']
        target_file = case['file']
        target_qname = case['qname']
        target_key = f"{target_file}::{target_qname}"
        
        funcs, _, _, _ = await asyncio.to_thread(
            candidate_functions, root, symptom, hop=0.5, max_funcs=100, extra_terms=[], expand=False
        )
        
        # INJECT THE TRUE BUG IF IT WAS MISSED
        if target_key not in funcs:
            fi = next((i for i, p in enumerate(web.files) if p.replace('\\', '/').endswith(target_file)), None)
            if fi is not None:
                funcs[target_key] = {
                    'fi': fi, 'path': web.files[fi], 'rel': target_file, 'name': target_qname, 'score': 100.0, 'lines': []
                }
        
        hybrid_scores = {}
        for k, info in funcs.items():
            path = info['path']
            try:
                with open(path, 'r', encoding='utf-8', errors='replace') as f:
                    src = f.read()
                sym = c2e.SymbolDict()
                units = c2e.units_for_source(src, path, sym)
                unit_eng = next((u.english for u in units if u.qname == info['name']), "")
                
                if not unit_eng:
                    hybrid_scores[k] = 0.0
                    continue
                    
                score = structural_intent_score(symptom, unit_eng)
                hybrid_scores[k] = score + (info.get('score', 0.0) * 0.0001)
            except Exception:
                hybrid_scores[k] = 0.0
                
        hybrid_ranked = sorted(hybrid_scores.items(), key=lambda x: -x[1])
        zero_score = [k for k, v in hybrid_scores.items() if v <= 0.01]
        
        target_score = 0.0
        for k, info in funcs.items():
            if k == target_key:
                try:
                    with open(info['path'], 'r', encoding='utf-8', errors='replace') as f:
                        src = f.read()
                    sym = c2e.SymbolDict()
                    units = c2e.units_for_source(src, info['path'], sym)
                    u_eng = next((u.english for u in units if u.qname == info['name']), "")
                    target_score = structural_intent_score(symptom, u_eng) if u_eng else 0.0
                except:
                    pass
                break
        
        survived = target_key not in zero_score
        
        print(f"Case: {symptom[:40]}...")
        print(f"  -> Total Candidates (including injected bug): {len(funcs)}")
        print(f"  -> Noise Filtered: {len(zero_score)} / {len(funcs) - 1}")
        print(f"  -> True Bug Intent Score: {target_score:.2f} (Survived: {survived})")
        print(f"  -> True Bug Final Rank: {next((i for i,x in enumerate(hybrid_ranked) if x[0]==target_key), -1) + 1}\n")

if __name__ == '__main__':
    asyncio.run(eval_hybrid())
