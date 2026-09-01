import sys, json, asyncio
sys.path.insert(0, 'd:/Aeve')
import code2english as c2e
from thinking.web_locator import candidate_functions, _web

# We are testing Case 0 (gios boolean flipped)
symptom = "async setup entry on my gios always reports off. It never shows as enabled no matter what I do."
target_file = "homeassistant/components/gios/__init__.py"
target_qname = "async_setup_entry"
target_key = f"{target_file}::{target_qname}"

def get_english(info):
    try:
        with open(info['path'], 'r', encoding='utf-8', errors='replace') as f:
            src = f.read()
        sym = c2e.SymbolDict()
        units = c2e.units_for_source(src, info['path'], sym)
        return next((u.english for u in units if u.qname == info['name']), "")
    except:
        return ""

async def evaluate_single_bug():
    root = 'd:/ha_core'
    web = _web(root)
    
    try:
        llm_intent = json.load(open('d:/Aeve/subagent_intent_0.json'))
    except:
        print("Waiting for subagent_intent_0.json to be created...")
        return
        
    # 2. Phase 1 Retrieval
    combined_symptom = symptom + " " + " ".join(llm_intent.get("keywords", []))
    print(f"Fetching candidates using expanded query: {combined_symptom}")
    funcs, _, _, _ = await asyncio.to_thread(
        candidate_functions, root, combined_symptom, hop=0.5, max_funcs=900, extra_terms=[], expand=False
    )
    
    print(f"Total candidates retrieved: {len(funcs)}")
    if target_key not in funcs:
        print("WARNING: Lexical engine missed the true bug entirely despite the keywords!")
        # Inject it so we can test the Phase 3 ranking logic
        fi = next((i for i, p in enumerate(web.files) if p.replace('\\', '/').endswith(target_file)), None)
        if fi is not None:
            funcs[target_key] = {'fi': fi, 'path': web.files[fi], 'rel': target_file, 'name': target_qname, 'score': 0.1, 'lines': []}
            print("Injected target file manually to verify Phase 3 Ranking.")
            
    # 3. Phase 3 English Sequence Overlap Ranking
    scores = {}
    
    for k, info in funcs.items():
        eng_text = get_english(info)
        if not eng_text:
            scores[k] = 0.0
            continue
            
        score = 0
        
        # Check if it matches the target function name structurally
        if llm_intent["target_function_name"].lower() in eng_text.lower():
            score += 10
            
        # Check the logic overlap
        for logic in llm_intent["expected_logic"]:
            action = logic["action"].lower()
            expected_val = logic["expected_value"].lower()
            
            lines = eng_text.split('\n')
            for line in lines:
                if line.strip().startswith(action):
                    if expected_val == "true" and "false" in line.lower():
                        score += 100 # VALUE_DIVERGENCE
                    elif expected_val == "true" and "true" in line.lower():
                        score += 50 # OK
                    elif expected_val == "false" and "true" in line.lower():
                        score += 100 # VALUE_DIVERGENCE
                        
        # Length Penalty to prevent massive functions from hoarding points
        length = max(1, len(eng_text.split('\n')))
        length_penalty = max(1.0, length / 10.0) # Penalize functions longer than 10 lines
        
        scores[k] = (score / length_penalty) + (funcs[k].get('score', 0.0) * 0.0001)
        
    # 4. Rank
    ranked = sorted(scores.items(), key=lambda x: -x[1])
    keys = [k for k, v in ranked]
    rank = keys.index(target_key) + 1 if target_key in keys else 999
    
    print(f"\nTarget Bug: {target_key}")
    print(f"Rank: {rank} out of {len(funcs)}")
    
    # Print the top 5
    print("\n--- TOP 5 RANKED CANDIDATES (ENGLISH VALUE DIVERGENCE + PENALTY) ---")
    for k, v in ranked[:5]:
        marker = " <--- TRUE BUG!" if k == target_key else ""
        print(f"[{v:7.2f}] {k}{marker}")

if __name__ == '__main__':
    asyncio.run(evaluate_single_bug())
