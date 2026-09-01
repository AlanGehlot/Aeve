import os
import sys
import json
import time
from collections import defaultdict
import asyncio

sys.path.insert(0, 'd:/Aeve')
import code2english as c2e
from thinking.web_locator import candidate_functions, _WEB_CACHE
import c2e_web

try:
    import nltk
    from nltk.corpus import wordnet as wn
    nltk.download('wordnet', quiet=True)
except ImportError:
    wn = None


def structural_intent_score(symptom: str, english_text: str) -> float:
    """
    Score the translated English code block against the symptom using structural patterns.
    This simulates the "intent matching over generated dictionary" the user described.
    """
    score = 0.0
    eng_lower = english_text.lower()
    sym_lower = symptom.lower()
    
    # Simple structural mapping based on WordNet/Synonyms concepts
    # "reports off" -> "return FALSE"
    if any(w in sym_lower for w in ["off", "disabled", "never", "fails"]):
        if "return false" in eng_lower:
            score += 10.0
    
    if any(w in sym_lower for w in ["on", "enabled", "always", "true"]):
        if "return true" in eng_lower:
            score += 10.0
            
    # Add points for any symptom words that directly hit the english translation dictionary
    sym_words = set(c2e_web.W.english_words(symptom))
    eng_words = set(c2e_web.W.english_words(english_text))
    
    overlap = sym_words.intersection(eng_words)
    score += len(overlap) * 1.0
    
    # Wordnet synonym matching (as requested by user)
    if wn:
        for w in sym_words:
            if w in eng_words:
                continue
            # Try synonyms
            for syn in wn.synsets(w):
                for lemma in syn.lemmas():
                    lw = lemma.name().lower()
                    if lw in eng_words:
                        score += 0.5
                        break
    
    return score

async def eval_hybrid():
    cases = json.load(open('cases.json'))
    root = 'd:/ha_core'
    
    print(f"Testing {len(cases)} cases...")
    
    # Tracking metrics
    original_top5 = 0
    hybrid_top5 = 0
    functions_filtered = 0
    total_initial_functions = 0
    
    for case in cases:
        symptom = case['symptom']
        target_file = case['file']
        target_qname = case['qname']
        target_key = f"{target_file}::{target_qname}"
        
        # 1. Grab candidates using Lexical Phase 2
        funcs, named, nfiles, timing = await asyncio.to_thread(
            candidate_functions, root, symptom, hop=0.5, max_funcs=900, extra_terms=[], expand=False
        )
        
        total_initial_functions += len(funcs)
        
        # Original ranking is just the score from web.compose
        orig_ranked = sorted(funcs.items(), key=lambda x: -x[1]['score'])
        orig_top5_keys = [k for k, v in orig_ranked[:5]]
        if target_key in orig_top5_keys:
            original_top5 += 1
            
        # 2. Translate grabbed lines/functions to English & Score Intent
        hybrid_scores = {}
        for k, info in funcs.items():
            path = info['path']
            try:
                with open(path, 'r', encoding='utf-8', errors='replace') as f:
                    src = f.read()
            except:
                hybrid_scores[k] = 0.0
                continue
                
            # Parse AST and translate to english
            sym = c2e.SymbolDict()
            try:
                units = c2e.units_for_source(src, path, sym)
                # find the specific function unit
                unit_eng = ""
                for u in units:
                    if u.qname == info['name']:
                        unit_eng = u.english
                        break
                
                if not unit_eng:
                    hybrid_scores[k] = 0.0
                    continue
                    
                # 3. Intent Matching
                score = structural_intent_score(symptom, unit_eng)
                hybrid_scores[k] = score + (info['score'] * 0.01) # keep small base score as tiebreaker
                
            except Exception as e:
                hybrid_scores[k] = 0.0
                
        # 4. Rank by Hybrid Intent Score
        hybrid_ranked = sorted(hybrid_scores.items(), key=lambda x: -x[1])
        
        # How many functions scored 0 intent and got effectively filtered?
        zero_score = [k for k, v in hybrid_scores.items() if v <= 0.01]
        functions_filtered += len(zero_score)
        
        hybrid_top5_keys = [k for k, v in hybrid_ranked[:5]]
        if target_key in hybrid_top5_keys:
            hybrid_top5 += 1
            
        print(f"Case: {symptom[:40]}... | Orig Rank: {next((i for i,x in enumerate(orig_ranked) if x[0]==target_key), -1)} | Hybrid Rank: {next((i for i,x in enumerate(hybrid_ranked) if x[0]==target_key), -1)} | Filtered: {len(zero_score)}/{len(funcs)}")

    print("\n--- RESULTS ---")
    print(f"Total Initial Functions Grabbed: {total_initial_functions}")
    print(f"Functions Filtered out (Zero Intent): {functions_filtered} ({(functions_filtered/total_initial_functions)*100:.1f}%)")
    print(f"Original Lexical Top-5 Hit Rate: {original_top5}/{len(cases)} ({(original_top5/len(cases))*100:.1f}%)")
    print(f"Hybrid NLP Top-5 Hit Rate: {hybrid_top5}/{len(cases)} ({(hybrid_top5/len(cases))*100:.1f}%)")

if __name__ == '__main__':
    asyncio.run(eval_hybrid())
