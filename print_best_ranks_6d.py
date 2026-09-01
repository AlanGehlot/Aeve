import json

data = json.load(open('d:/Aeve/raw_scores_6d.json'))

w_lex = 0.0
w_lcs = 1.0
w_fname = 5.0
w_calls = 0.0
w_conds = 0.0
w_rets = 0.0

print("--- RANKS ---")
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
    print(f"Case {idx_str:2s} | Rank: {rank:3d} | {target_key}")
