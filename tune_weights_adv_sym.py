import json
import itertools
from collections import defaultdict

def evaluate_weights_file_level(data, w_lex, w_adv):
    hits = [0, 0, 0]
    for idx_str, case_data in data.items():
        target_key = case_data['target_key']
        target_file = target_key.split('::')[0]
        scores = case_data['scores']
        
        file_scores = defaultdict(list)
        for k, s in scores.items():
            score = w_lex * s.get('lexical', 0) + w_adv * s.get('advanced_sym', 0)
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
    print("Loading ADV SYM scores...")
    data = json.load(open('d:/Aeve/raw_scores_adv_sym.json'))
    
    print("Running Grid Search (File-Level Aggregation)...")
    weights = [0.0, 0.1, 0.5, 1.0, 2.0, 5.0, 10.0]
    
    best_hit10 = -1
    best_hit1 = -1
    best_w = None
    
    for comb in itertools.product(weights, repeat=2):
        hits = evaluate_weights_file_level(data, *comb)
        if hits[2] > best_hit10 or (hits[2] == best_hit10 and hits[0] > best_hit1):
            best_hit10 = hits[2]
            best_hit1 = hits[0]
            best_w = comb
            
    print("\n=== OPTIMAL WEIGHTS FOUND ===")
    print(f"W_Lexical: {best_w[0]}")
    print(f"W_Adv_Sym: {best_w[1]}")
    
    best_hits = evaluate_weights_file_level(data, *best_w)
    print(f"\n--- PERFORMANCE ---")
    print(f"Hit @ 1:  {best_hits[0]} / 20")
    print(f"Hit @ 5:  {best_hits[1]} / 20")
    print(f"Hit @ 10: {best_hits[2]} / 20")

if __name__ == '__main__':
    main()
