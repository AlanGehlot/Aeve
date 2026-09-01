import json
d = json.load(open('d:/Aeve/raw_scores_3d.json'))
target = d['19']['target_key']
print(f"Case 19 True Function: {d['19']['scores'][target]}")

print("Top 10 raw scores for Case 19 by DFG:")
scores = d['19']['scores']
ranked = sorted(scores.items(), key=lambda x: -x[1]['dfg'])
for k, v in ranked[:10]:
    print(f"{v['dfg']:.2f} | {k}")
    
print("\nTop 10 raw scores for Case 19 by LCS:")
ranked = sorted(scores.items(), key=lambda x: -x[1]['lcs'])
for k, v in ranked[:10]:
    print(f"{v['lcs']} | {k}")
