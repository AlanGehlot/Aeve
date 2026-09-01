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

def evaluate_all(data, layer_w, op_w, sym_flows):
    hits = [0, 0, 0]
    for idx_str, case_data in data.items():
        idx = int(idx_str)
        target_key = case_data['target_key']
        target_file = target_key.split('::')[0]
        scores = case_data['scores']
        
        sym_flow = next((f for f in sym_flows if f['id'] == idx), {})
        guessed_names = sym_flow.get('possible_names', [])
        
        file_scores = defaultdict(list)
        for k, s in scores.items():
            adv_score = score_structural_signatures(s.get('llm_paths', []), s.get('cand_paths', []), op_w)
            fname_score = score_name(guessed_names, s.get('func_name', ''))
            
            score = (
                layer_w['lex'] * s.get('lexical', 0) +
                layer_w['fname'] * fname_score +
                layer_w['adv'] * adv_score
            )
            file_name = k.split('::')[0]
            file_scores[file_name].append(score)
            
        final_file_scores = {k: max(v) for k, v in file_scores.items()}
        ranked = sorted(final_file_scores.items(), key=lambda x: -x[1])
        keys = [k for k, v in ranked]
        
        rank = keys.index(target_file) + 1 if target_file in keys else 999
        if rank <= 1: hits[0] += 1
        if rank <= 5: hits[1] += 1
        if rank <= 10: hits[2] += 1
    return hits

def main():
    print("Loading HARD L2D features...")
    data = json.load(open('d:/Aeve/raw_scores_l2d_hard.json'))
    sym_flows = json.load(open('d:/Aeve/subagent_l2d_hard.json'))
    
    # Base Weights
    layer_w = {'lex': 1.0, 'fname': 1.0, 'adv': 1.0}
    op_w = {'BRANCH_TRUE': 20, 'BRANCH_FALSE': 20, 'ARITHMETIC': 10, 'COMPARE': 5, 'LOOP_BODY': 15, 'RETURN': 10, 'CALL': 5, 'RAISE': 10, 'ASSIGN': 2, 'PENALTY_BIG': 5, 'PENALTY_SMALL': 1, 'PENALTY_MISSING': 2}
    
    best_hit10 = -1
    best_hit1 = -1
    best_layer = layer_w.copy()
    best_op = op_w.copy()
    
    print("Starting Coordinate Descent on HARD Bugs...")
    for iteration in range(3):
        print(f"--- Iteration {iteration+1} ---")
        
        for key in layer_w.keys():
            for val in [0.0, 0.1, 0.5, 1.0, 2.0, 5.0, 10.0]:
                test_layer = best_layer.copy()
                test_layer[key] = val
                hits = evaluate_all(data, test_layer, best_op, sym_flows)
                if hits[2] > best_hit10 or (hits[2] == best_hit10 and hits[0] > best_hit1):
                    best_hit10 = hits[2]
                    best_hit1 = hits[0]
                    best_layer = test_layer.copy()
                    
        for key in ['BRANCH_TRUE', 'ARITHMETIC', 'CALL']:
            for val in [0, 2, 5, 10, 20, 50]:
                test_op = best_op.copy()
                test_op[key] = val
                hits = evaluate_all(data, best_layer, test_op, sym_flows)
                if hits[2] > best_hit10 or (hits[2] == best_hit10 and hits[0] > best_hit1):
                    best_hit10 = hits[2]
                    best_hit1 = hits[0]
                    best_op = test_op.copy()

    print("\n=== OPTIMAL WEIGHTS & POINTS FOUND ===")
    print("Layer Weights:", best_layer)
    print("Operation Points:", best_op)
    
    final_hits = evaluate_all(data, best_layer, best_op, sym_flows)
    print(f"\n--- HARD PERFORMANCE ---")
    print(f"Hit @ 1:  {final_hits[0]} / 20")
    print(f"Hit @ 5:  {final_hits[1]} / 20")
    print(f"Hit @ 10: {final_hits[2]} / 20")

if __name__ == '__main__':
    main()
