import sys, json, asyncio, ast
import difflib
sys.path.insert(0, 'd:/Aeve')
from thinking.web_locator import candidate_functions, _web
from advanced_symbolic_scorer import get_structural_signature, score_structural_signatures

cases = json.load(open('d:/Aeve/cases_ln.json'))
blind = json.load(open('d:/Aeve/symptoms_ln_blind.json'))

def get_function_source(path, func_name):
    if not path.startswith('d:/LN/'):
        path = 'd:/LN/' + path.replace('\\', '/')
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

async def dump_ln_scores():
    root = 'd:/LN'
    web = _web(root)
    
    try:
        symbolic_flows = json.load(open('d:/Aeve/subagent_ln_symbolic.json'))
    except:
        print("Waiting for subagent_ln_symbolic.json...")
        return
        
    raw_scores_dump = {}
    
    for idx, case in enumerate(cases):
        symptom = blind[idx]['symptom']
        target_file = case['file'].split('d:/LN/')[-1]
        target_qname = case['qname']
        target_key = f"{target_file}::{target_qname}"
        
        print(f"Processing Case {idx}...")
        
        sym_flow = next((f for f in symbolic_flows if f['id'] == idx), {})
        llm_code = sym_flow.get('flow_pseudo_code', '')
        possible_names = sym_flow.get('possible_names', [])
        
        llm_sig = get_structural_signature(llm_code)
        
        combined_symptom = symptom + " " + " ".join(possible_names)
        # Search all candidate functions in D:/LN
        funcs, _, _, _ = await asyncio.to_thread(
            candidate_functions, root, combined_symptom, hop=0.5, max_funcs=900, extra_terms=[], expand=False
        )
        
        # Ensure target is in funcs if it wasn't found by lexical
        if target_key not in funcs:
            fi = next((i for i, p in enumerate(web.files) if p.replace('\\', '/').endswith(target_file)), None)
            if fi is not None:
                funcs[target_key] = {'fi': fi, 'path': web.files[fi], 'rel': target_file, 'name': target_qname, 'score': 0.0, 'lines': [1]}
                
        scores = {}
        for k, info in funcs.items():
            path = info['path']
            func_name = info['name'].split('.')[-1]
            
            lexical = funcs[k].get('score', 0.0)
            
            cand_source = get_function_source(path, func_name)
            if cand_source:
                cand_sig = get_structural_signature(cand_source)
                adv_score = score_structural_signatures(llm_sig, cand_sig)
            else:
                cand_sig = []
                adv_score = 0.0
                
            scores[k] = {
                'lexical': lexical,
                'advanced_sym': adv_score,
                'llm_sig': llm_sig,
                'cand_sig': cand_sig
            }
            
        raw_scores_dump[idx] = {
            'target_key': target_key,
            'scores': scores
        }
        
    with open('d:/Aeve/raw_scores_ln.json', 'w') as f:
        json.dump(raw_scores_dump, f, indent=2)
    print("Done! Dumped to raw_scores_ln.json")

if __name__ == '__main__':
    asyncio.run(dump_ln_scores())
