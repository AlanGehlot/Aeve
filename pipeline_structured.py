import sys, json, asyncio, ast
import difflib
sys.path.insert(0, 'd:/Aeve')
from pipeline_3_layers import SymbolicExecutor

cases = json.load(open('d:/Aeve/cases_real.json'))

def fuzzy_list_match(expected_list, actual_list):
    if not expected_list or not actual_list:
        return 0.0
    score = 0.0
    for exp in expected_list:
        best = 0.0
        for act in actual_list:
            ratio = difflib.SequenceMatcher(None, str(exp).lower(), str(act).lower()).ratio()
            if ratio > best:
                best = ratio
        score += best
    return (score / len(expected_list)) * 100.0

async def fast_dump_structured_scores():
    structured_flows = json.load(open('d:/Aeve/subagent_flow_20_structured.json'))
    scores_3d = json.load(open('d:/Aeve/raw_scores_3d.json'))
    
    raw_scores_dump = {}
    
    for idx_str, case_data in scores_3d.items():
        idx = int(idx_str)
        target_key = case_data['target_key']
        scores = case_data['scores']
        
        print(f"Processing Case {idx}...")
        
        struct_flow = next((f for f in structured_flows if f['id'] == idx), {})
        exp_func_name = struct_flow.get('guessed_function_name', '')
        exp_calls = struct_flow.get('expected_calls', [])
        exp_conds = struct_flow.get('expected_conditions', [])
        exp_rets = struct_flow.get('expected_returns', [])
        
        for k, s in scores.items():
            path, func_name = k.split('::')
            
            # keep existing 3d scores
            lexical = s.get('lexical', 0.0)
            lcs = s.get('lcs', 0.0)
            dfg = s.get('dfg', 0.0) # we'll replace this dfg with the structured ones
            
            func_name_score = difflib.SequenceMatcher(None, exp_func_name.lower(), func_name.lower()).ratio() * 100 if exp_func_name else 0.0
            calls_score = 0.0
            conds_score = 0.0
            rets_score = 0.0
            
            try:
                # AST Extraction for structured scoring
                with open(path, 'r', encoding='utf-8') as f:
                    source = f.read()
                cand_tree = ast.parse(source)
                cand_funcs = [n for n in ast.walk(cand_tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == func_name]
                if cand_funcs:
                    exe = SymbolicExecutor()
                    cand_paths = exe.run_function(cand_funcs[0])
                    
                    actual_returns = [p.returns[-1] for p in cand_paths if p.returns]
                    actual_conds = []
                    for p in cand_paths:
                        actual_conds.extend(p.path_condition)
                    
                    actual_calls = []
                    for node in ast.walk(cand_funcs[0]):
                        if isinstance(node, ast.Call):
                            if isinstance(node.func, ast.Name):
                                actual_calls.append(node.func.id)
                            elif isinstance(node.func, ast.Attribute):
                                actual_calls.append(node.func.attr)
                                
                    calls_score = fuzzy_list_match(exp_calls, actual_calls)
                    conds_score = fuzzy_list_match(exp_conds, actual_conds)
                    rets_score = fuzzy_list_match(exp_rets, actual_returns)
            except Exception:
                pass
                
            scores[k] = {
                'lexical': lexical,
                'lcs': lcs,
                'func_name': func_name_score,
                'calls': calls_score,
                'conds': conds_score,
                'rets': rets_score
            }
            
        raw_scores_dump[idx] = {
            'target_key': target_key,
            'scores': scores
        }
        
    with open('d:/Aeve/raw_scores_6d.json', 'w') as f:
        json.dump(raw_scores_dump, f, indent=2)
    print("Done! Dumped to raw_scores_6d.json")

if __name__ == '__main__':
    asyncio.run(fast_dump_structured_scores())
