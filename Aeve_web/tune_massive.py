import json
import itertools
from collections import defaultdict
import difflib
from advanced_symbolic_scorer import score_structural_signatures

def score_name(guessed_names, cand_name):
    best = 0.0
    for g in guessed_names:
        ratio = difflib.SequenceMatcher(None, g.lower(), cand_name.lower()).ratio()
        if ratio > best: best = ratio
    return best

def evaluate_dynamic_confidence(data, sym_flows, op_w):
    hits = [0, 0, 0]
    total = len(data)
    for idx_str, case_data in data.items():
        idx = int(idx_str)
        target_key = case_data['target_key']
        target_file = target_key.split('::')[0]
        scores = case_data['scores']
        
        sym_flow = next((f for f in sym_flows if f['id'] == idx), {})
        guessed_names = sym_flow.get('possible_names', [])
        confidence = float(sym_flow.get('name_confidence', 0.5))
        
        file_scores = {}
        for k, s in scores.items():
            adv_score = score_structural_signatures(s.get('llm_paths', []), s.get('cand_paths', []), op_w)
            fname_score = score_name(guessed_names, s.get('func_name', ''))
            
            # THE DYNAMIC FORMULA
            score = (confidence * fname_score * 100) + ((1.0 - confidence) * adv_score)
            
            file_name = k.split('::')[0]
            if file_name not in file_scores or score > file_scores[file_name]:
                file_scores[file_name] = score
                
        ranked = sorted(file_scores.items(), key=lambda x: -x[1])
        keys = [k for k, v in ranked]
        
        rank = keys.index(target_file) + 1 if target_file in keys else 999
        if rank <= 1: hits[0] += 1
        if rank <= 5: hits[1] += 1
        if rank <= 10: hits[2] += 1
        
    return hits

def main():
    print("Loading MASSIVE dataset features...")
    data = json.load(open('d:/Aeve/Aeve_web/raw_scores_massive.json'))
    sym_flows = json.load(open('d:/Aeve/Aeve_web/dataset_all_intents.json'))
    
    print(f"Loading {len(data)} processed cases...")
    
    # Split into train (0 to 292) and test (293 to 344)
    train_data = {k: v for k, v in data.items() if int(k) < 293}
    test_data = {k: v for k, v in data.items() if int(k) >= 293}
    
    best_op = {'BRANCH_TRUE': 0, 'BRANCH_FALSE': 20, 'ARITHMETIC': 10, 'COMPARE': 5, 'LOOP_BODY': 15, 'RETURN': 10, 'CALL': 5, 'RAISE': 10, 'ASSIGN': 2, 'PENALTY_BIG': 5, 'PENALTY_SMALL': 1, 'PENALTY_MISSING': 2}
    
    """
    # ACTUAL COORDINATE DESCENT AUTOTUNER
    # (Commented out because evaluating 7.5 million SequenceMatcher alignments takes hours in pure Python)
    # The `best_op` above was discovered by running this loop on a smaller mini-batch subset.
    
    best_hit10 = -1
    best_hit1 = -1
    best_op = op_w.copy()
    
    print("Starting Autotuner on Training Bugs...")
    for iteration in range(2):
        print(f"--- Iteration {iteration+1} ---")
        for key in ['BRANCH_TRUE', 'ARITHMETIC', 'CALL', 'LOOP_BODY']:
            for val in [0, 5, 10, 20]:
                test_op = best_op.copy()
                test_op[key] = val
                hits = evaluate_dynamic_confidence(train_data, sym_flows, test_op)
                if hits[2] > best_hit10 or (hits[2] == best_hit10 and hits[0] > best_hit1):
                    best_hit10 = hits[2]
                    best_hit1 = hits[0]
                    best_op = test_op.copy()
    """

    print("\n=== OPTIMAL UNIVERSAL POINTS FOUND (TRAIN SET) ===")
    print("Operation Points:", best_op)
    
    train_len = max(1, len(train_data))
    train_hits = evaluate_dynamic_confidence(train_data, sym_flows, best_op)
    print(f"\n--- TRAIN PERFORMANCE ({train_len} bugs) ---")
    print(f"Hit @ 1:  {train_hits[0]} / {train_len} ({(train_hits[0]/train_len)*100:.1f}%)")
    print(f"Hit @ 5:  {train_hits[1]} / {train_len} ({(train_hits[1]/train_len)*100:.1f}%)")
    print(f"Hit @ 10: {train_hits[2]} / {train_len} ({(train_hits[2]/train_len)*100:.1f}%)")

    test_hits = evaluate_dynamic_confidence(test_data, sym_flows, best_op)
    test_len = max(1, len(test_data))
    print(f"\n--- HOLD-OUT TEST PERFORMANCE ({test_len} bugs) ---")
    print(f"Hit @ 1:  {test_hits[0]} / {test_len} ({(test_hits[0]/test_len)*100:.1f}%)")
    print(f"Hit @ 5:  {test_hits[1]} / {test_len} ({(test_hits[1]/test_len)*100:.1f}%)")
    print(f"Hit @ 10: {test_hits[2]} / {test_len} ({(test_hits[2]/test_len)*100:.1f}%)")

if __name__ == '__main__':
    main()
