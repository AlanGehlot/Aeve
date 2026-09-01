import json

data = json.load(open('d:/Aeve/raw_scores_3d.json'))

w_lex = 0
w_lcs = 0.1
w_dfg = 0.1

print("--- RANKS ---")
for idx_str, case_data in data.items():
    target_key = case_data['target_key']
    scores = case_data['scores']
    
    final_scores = {}
    for k, s in scores.items():
        final_scores[k] = (w_lex * s['lexical']) + (w_lcs * s['lcs']) + (w_dfg * s['dfg'])
        
    ranked = sorted(final_scores.items(), key=lambda x: -x[1])
    keys = [k for k, v in ranked]
    
    rank = keys.index(target_key) + 1 if target_key in keys else 999
    print(f"Case {idx_str:2s} | Rank: {rank:3d} | {target_key}")
