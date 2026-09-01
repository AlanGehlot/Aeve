import sys
import os
import c2e_web as W
from thinking.web_locator import _web, _expand_terms
import code2english as c2e

def main():
    print("Loading web...")
    sys.stdout.flush()
    web = _web('d:/ha_core')
    
    print("Web loaded.")
    sys.stdout.flush()
    
    symptom = 'my enigma2 always reports off and never shows as enabled no matter what I do'
    sym_words = W.english_words(symptom)
    
    print("Extracting path_words...")
    sys.stdout.flush()
    path_words = set()
    for fi, path in enumerate(web.files):
        rel = os.path.relpath(path, 'd:/ha_core')
        parts = rel.replace('\\', '/').split('/')
        for p in parts:
            name = os.path.splitext(p)[0]
            for w in c2e.split_identifier(name).split():
                if len(w) >= 3 and w.isalpha():
                    path_words.add(w.lower())
                    
    print("Expanding terms...")
    sys.stdout.flush()
    extra_terms = list(set(sym_words) & path_words)
    words, added = _expand_terms(sym_words, web, extra_terms)
    
    print("Finding scope...")
    sys.stdout.flush()
    only, named = web.scope_of(sym_words, symptom=symptom)
    
    print("Landing english...")
    sys.stdout.flush()
    landed = web.land_english(words, only=only or None, hop=0.5)
    
    print(f"Landed tokens: {list(landed.keys())}")
    sys.stdout.flush()
    
    target_rel = 'homeassistant/components/enigma2/__init__.py'
    target_fi = -1
    for fi, p in enumerate(web.files):
        if os.path.relpath(p, 'd:/ha_core').replace('\\', '/') == target_rel:
            target_fi = fi
            break
            
    if target_fi == -1:
        print("File not found")
        return
        
    print(f"Target fi: {target_fi}, In only? {only is None or target_fi in only}")
    sys.stdout.flush()
    
    print("Lines:")
    sys.stdout.flush()
    found = False
    for fi, li, seq in web.lines:
        if fi == target_fi:
            hit = [t for t in set(seq) if t in landed]
            w = sum(landed[t] * min(web.idf(t), 6.0) * W.tok_weight(t) for t in hit) / (1.0 + 0.06 * len(seq))
            odd, why = web.oddity(seq) if web._cooc_built else (0.0, "")
            sc = w + 3.0 * odd
            if len(hit) > 0:
                found = True
                print(f"  Line {li+1}: {seq} -> hit={hit}, w={w:.3f}")
                sys.stdout.flush()
    if not found:
        print("No lines intersected.")
    print("DONE.")
    sys.stdout.flush()

if __name__ == '__main__':
    main()
