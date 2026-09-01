import json
import itertools

def evaluate_weights(data, w_lex, w_lcs, w_fname, w_calls, w_conds, w_rets):
    hits = [0, 0, 0]
    for idx_str, case_data in data.items():
        target_key = case_data['target_key']
        scores = case_data['scores']
        
        final_scores = {}
        for k, s in scores.items():
            final_scores[k] = (
                w_lex * s.get('lexical', 0) +
                w_lcs * s.get('lcs', 0) +
                w_fname * s.get('func_name', 0) +
                w_calls * s.get('calls', 0) +
                w_conds * s.get('conds', 0) +
                w_rets * s.get('rets', 0)
            )
            
        ranked = sorted(final_scores.items(), key=lambda x: -x[1])
        keys = [k for k, v in ranked]
        
        rank = keys.index(target_key) + 1 if target_key in keys else 999
        if rank <= 1: hits[0] += 1
        if rank <= 5: hits[1] += 1
        if rank <= 10: hits[2] += 1
    return hits

def main():
    print("Loading 6D scores...")
    data = json.load(open('d:/Aeve/raw_scores_6d.json'))
    
    print("Running Grid Search...")
    weights = [0.0, 1.0, 2.0, 5.0]
    
    best_hit10 = -1
    best_hit1 = -1
    best_w = None
    
    for comb in itertools.product(weights, repeat=6):
        hits = evaluate_weights(data, *comb)
        # Prioritize Hit@10, then Hit@1
        if hits[2] > best_hit10 or (hits[2] == best_hit10 and hits[0] > best_hit1):
            best_hit10 = hits[2]
            best_hit1 = hits[0]
            best_w = comb
            
    print("\n=== OPTIMAL WEIGHTS FOUND ===")
    print(f"W_Lexical: {best_w[0]}")
    print(f"W_LCS:     {best_w[1]}")
    print(f"W_FuncName:{best_w[2]}")
    print(f"W_Calls:   {best_w[3]}")
    print(f"W_Conds:   {best_w[4]}")
    print(f"W_Rets:    {best_w[5]}")
    
    best_hits = evaluate_weights(data, *best_w)
    print(f"\n--- PERFORMANCE ---")
    print(f"Hit @ 1:  {best_hits[0]} / 20")
    print(f"Hit @ 5:  {best_hits[1]} / 20")
    print(f"Hit @ 10: {best_hits[2]} / 20")

if __name__ == '__main__':
    main()
