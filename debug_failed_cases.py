import json

scores_6d = json.load(open('d:/Aeve/raw_scores_6d.json'))
struct_flows = json.load(open('d:/Aeve/subagent_flow_20_structured.json'))

failed_cases = [4, 8, 9, 12, 13, 14, 19]

print("--- WHY IT'S NOT 100% (The Failed Cases) ---")
for idx in failed_cases:
    target_key = scores_6d[str(idx)]['target_key']
    true_func = target_key.split('::')[-1]
    
    struct_flow = next((f for f in struct_flows if f['id'] == idx), {})
    guessed_func = struct_flow.get('guessed_function_name', '')
    
    print(f"Case {idx:2d}:")
    print(f"  True Function:    {true_func}")
    print(f"  LLM Guessed:      {guessed_func}")
    if true_func != guessed_func:
        print("  -> MISMATCH! (W_FuncName = 0 points)")
    print()
