import json
import itertools
from collections import defaultdict
import difflib
import random

def score_sig(llm_ops, cand_ops, op_weights):
    if not llm_ops or not cand_ops: return 0.0
    matcher = difflib.SequenceMatcher(None, llm_ops, cand_ops)
    score = 0.0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == 'equal':
            for op in llm_ops[i1:i2]:
                score += op_weights.get(op, 1)
        elif tag == 'insert':
            for op in cand_ops[j1:j2]:
                if op in ['LOOP', 'BRANCH']: score -= op_weights.get('PENALTY_BIG', 5)
                else: score -= op_weights.get('PENALTY_SMALL', 1)
        elif tag == 'delete':
            for op in llm_ops[i1:i2]:
                score -= op_weights.get('PENALTY_MISSING', 2)
    return max(0.0, score)

def evaluate_all(data, layer_w, op_w):
    hits = [0, 0, 0]
    for idx_str, case_data in data.items():
        target_key = case_data['target_key']
        target_file = target_key.split('::')[0]
        scores = case_data['scores']
        
        file_scores = defaultdict(list)
        for k, s in scores.items():
            adv_score = score_sig(s.get('llm_sig', []), s.get('cand_sig', []), op_w)
            
            score = (
                layer_w['lex'] * s.get('lexical', 0) +
                layer_w['lcs'] * s.get('lcs', 0) +
                layer_w['fname'] * s.get('func_name', 0) +
                layer_w['calls'] * s.get('calls', 0) +
                layer_w['conds'] * s.get('conds', 0) +
                layer_w['rets'] * s.get('rets', 0) +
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
    print("Loading all features...")
    data = json.load(open('d:/Aeve/raw_scores_all_features.json'))
    
    # Initial Baseline
    layer_w = {'lex': 0, 'lcs': 1, 'fname': 5, 'calls': 0, 'conds': 0, 'rets': 0, 'adv': 1}
    op_w = {'BRANCH': 20, 'ARITHMETIC': 10, 'COMPARE': 5, 'LOOP': 15, 'RETURN': 10, 'CALL': 2, 'RAISE': 10, 'PENALTY_BIG': 5, 'PENALTY_SMALL': 1, 'PENALTY_MISSING': 2}
    
    best_hit10 = -1
    best_hit1 = -1
    best_layer = layer_w.copy()
    best_op = op_w.copy()
    
    print("Starting Coordinate Descent Optimization...")
    
    # 5 iterations of coordinate descent
    for iteration in range(5):
        print(f"--- Iteration {iteration+1} ---")
        
        # Optimize Layer Weights
        print("Optimizing Layer Weights...")
        for key in layer_w.keys():
            for val in [0.0, 0.5, 1.0, 2.0, 5.0, 10.0]:
                test_layer = best_layer.copy()
                test_layer[key] = val
                hits = evaluate_all(data, test_layer, best_op)
                if hits[2] > best_hit10 or (hits[2] == best_hit10 and hits[0] > best_hit1):
                    best_hit10 = hits[2]
                    best_hit1 = hits[0]
                    best_layer = test_layer.copy()
                    print(f"  New Best Layer W! Hit@10={best_hit10}, {key}={val}")
                    
        # Optimize Operation Points
        print("Optimizing Op Points...")
        for key in op_w.keys():
            for val in [0, 2, 5, 10, 20, 50]:
                test_op = best_op.copy()
                test_op[key] = val
                hits = evaluate_all(data, best_layer, test_op)
                if hits[2] > best_hit10 or (hits[2] == best_hit10 and hits[0] > best_hit1):
                    best_hit10 = hits[2]
                    best_hit1 = hits[0]
                    best_op = test_op.copy()
                    print(f"  New Best Op W! Hit@10={best_hit10}, {key}={val}")

    print("\n=== OPTIMAL WEIGHTS & POINTS FOUND ===")
    print("Layer Weights:", best_layer)
    print("Operation Points:", best_op)
    
    final_hits = evaluate_all(data, best_layer, best_op)
    print(f"\n--- PERFORMANCE ---")
    print(f"Hit @ 1:  {final_hits[0]} / 20")
    print(f"Hit @ 5:  {final_hits[1]} / 20")
    print(f"Hit @ 10: {final_hits[2]} / 20")

if __name__ == '__main__':
    main()
