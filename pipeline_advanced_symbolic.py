import json
import ast
import re
import asyncio
from advanced_symbolic_scorer import get_structural_signature, score_structural_signatures

def get_function_source(path, func_name):
    # Fix: ensure absolute path
    if not path.startswith('d:/ha_core/'):
        path = 'd:/ha_core/' + path
        
    try:
        with open(path, 'r', encoding='utf-8') as f:
            source = f.read()
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name == func_name:
                    return ast.unparse(node)
    except Exception:
        pass
    return None

def pre_process_llm_code(code):
    if not code: return ""
    lines = code.split('\n')
    safe_lines = [l for l in lines if not l.strip().startswith('```')]
    code = '\n'.join(safe_lines)
    code = re.sub(r'%([a-zA-Z0-9_]+)%', r'__WILD_\1__', code)
    if '): ' in code:
        parts = code.split('): ', 1)
        body = parts[1].replace('; ', '\n    ').replace(';', '\n    ')
        body = re.sub(r'(if [^:]+:)\s*', r'\1\n        ', body)
        code = parts[0] + '):\n    ' + body
    return code

async def fast_dump_advanced_scores():
    scores_3d = json.load(open('d:/Aeve/raw_scores_3d.json'))
    symbolic_flows = json.load(open('d:/Aeve/subagent_flow_20_symbolic.json'))
    
    raw_scores_dump = {}
    
    for idx_str, case_data in scores_3d.items():
        idx = int(idx_str)
        target_key = case_data['target_key']
        scores = case_data['scores']
        
        print(f"Processing Case {idx}...")
        
        sym_flow = next((f for f in symbolic_flows if f['id'] == idx), {})
        llm_code = sym_flow.get('flow_pseudo_code', '')
        llm_code_safe = pre_process_llm_code(llm_code)
        
        llm_sig = get_structural_signature(llm_code_safe)
        
        for k, s in scores.items():
            path, func_name = k.split('::')
            lexical = s.get('lexical', 0.0)
            
            cand_source = get_function_source(path, func_name)
            if cand_source:
                cand_sig = get_structural_signature(cand_source)
                adv_score = score_structural_signatures(llm_sig, cand_sig)
            else:
                adv_score = 0.0
                
            scores[k] = {
                'lexical': lexical,
                'advanced_sym': adv_score
            }
            
        raw_scores_dump[idx] = {
            'target_key': target_key,
            'scores': scores
        }
        
    with open('d:/Aeve/raw_scores_adv_sym.json', 'w') as f:
        json.dump(raw_scores_dump, f, indent=2)
    print("Done! Dumped to raw_scores_adv_sym.json")

if __name__ == '__main__':
    asyncio.run(fast_dump_advanced_scores())
