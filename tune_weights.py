import json

def grid_search():
    print("Loading 3D scores...")
    try:
        data = json.load(open('d:/Aeve/raw_scores_3d.json'))
    except FileNotFoundError:
        print("raw_scores_3d.json not found yet.")
        return
        
    # Grid limits
    w_lex_range = [0, 0.001, 0.01, 0.1, 1, 10, 100, 1000]
    w_lcs_range = [0, 0.1, 1, 10, 100]
    w_dfg_range = [0, 0.1, 1, 10, 100]
    
    best_hit1 = -1
    best_hit5 = -1
    best_hit10 = -1
    best_weights = None
    
    print("Running Grid Search...")
    
    for w_lex in w_lex_range:
        for w_lcs in w_lcs_range:
            for w_dfg in w_dfg_range:
                if w_lex == 0 and w_lcs == 0 and w_dfg == 0:
                    continue
                    
                hits1 = 0
                hits5 = 0
                hits10 = 0
                
                for idx_str, case_data in data.items():
                    target_key = case_data['target_key']
                    scores = case_data['scores']
                    
                    # Calculate total score for each candidate
                    final_scores = {}
                    for k, s in scores.items():
                        final_scores[k] = (w_lex * s['lexical']) + (w_lcs * s['lcs']) + (w_dfg * s['dfg'])
                        
                    # Rank them
                    ranked = sorted(final_scores.items(), key=lambda x: -x[1])
                    keys = [k for k, v in ranked]
                    
                    rank = keys.index(target_key) + 1 if target_key in keys else 999
                    
                    if rank <= 1: hits1 += 1
                    if rank <= 5: hits5 += 1
                    if rank <= 10: hits10 += 1
                    
                # Evaluate if this is the best
                # Primary objective: maximize Hit@10
                # Secondary objective: maximize Hit@1
                if hits10 > best_hit10 or (hits10 == best_hit10 and hits1 > best_hit1):
                    best_hit1 = hits1
                    best_hit5 = hits5
                    best_hit10 = hits10
                    best_weights = (w_lex, w_lcs, w_dfg)
                    
    print("\n=== OPTIMAL WEIGHTS FOUND ===")
    print(f"W_Lexical: {best_weights[0]}")
    print(f"W_LCS:     {best_weights[1]}")
    print(f"W_DFG:     {best_weights[2]}")
    print("\n--- PERFORMANCE ---")
    print(f"Hit @ 1:  {best_hit1} / 20")
    print(f"Hit @ 5:  {best_hit5} / 20")
    print(f"Hit @ 10: {best_hit10} / 20")

if __name__ == '__main__':
    grid_search()
