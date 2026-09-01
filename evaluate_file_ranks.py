import json
from collections import defaultdict

data = json.load(open('d:/Aeve/raw_scores_6d.json'))

w_lex = 0.0
w_lcs = 1.0
w_fname = 5.0
w_calls = 0.0
w_conds = 0.0
w_rets = 0.0

print("--- FILE-LEVEL RANKS ---")
for idx_str, case_data in data.items():
    target_key = case_data['target_key']
    target_file = target_key.split('::')[0]
    scores = case_data['scores']
    
    file_scores = defaultdict(list)
    for k, s in scores.items():
        score = (
            w_lex * s.get('lexical', 0) +
            w_lcs * s.get('lcs', 0) +
            w_fname * s.get('func_name', 0) +
            w_calls * s.get('calls', 0) +
            w_conds * s.get('conds', 0) +
            w_rets * s.get('rets', 0)
        )
        file_name = k.split('::')[0]
        file_scores[file_name].append(score)
        
    # Take the max score of any function in the file
    final_file_scores = {k: max(v) for k, v in file_scores.items()}
        
    ranked = sorted(final_file_scores.items(), key=lambda x: -x[1])
    keys = [k for k, v in ranked]
    
    rank = keys.index(target_file) + 1 if target_file in keys else 999
    print(f"Case {idx_str:2s} | Rank: {rank:3d} | {target_file}")
