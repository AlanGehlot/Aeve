import sys, json, asyncio, ast, re
sys.path.insert(0, 'd:/Aeve')
from thinking.web_locator import candidate_functions, _web
from advanced_symbolic_scorer import extract_symbolic_paths

cases = json.load(open('d:/Aeve/cases_l2d.json'))
blind = json.load(open('d:/Aeve/symptoms_l2d_blind.json'))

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

def get_function_source(path, func_name):
    if not path.startswith('d:/L2D/'):
        path = 'd:/L2D/' + path.replace('\\', '/')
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

async def dump_l2d_scores():
    root = 'd:/L2D'
    web = _web(root)
    
    symbolic_flows = json.load(open('d:/Aeve/subagent_l2d_symbolic.json'))
    raw_scores_dump = {}
    
    for idx, case in enumerate(cases):
        symptom = blind[idx]['symptom']
        target_file = case['file'].split('d:/L2D/')[-1]
        target_qname = case['qname']
        target_key = f"{target_file}::{target_qname}"
        
        print(f"Processing Case {idx}...", flush=True)
        
        sym_flow = next((f for f in symbolic_flows if f['id'] == idx), {})
        llm_code = sym_flow.get('flow_pseudo_code', '')
        possible_names = sym_flow.get('possible_names', [])
        
        llm_code_safe = pre_process_llm_code(llm_code)
        llm_paths = extract_symbolic_paths(llm_code_safe)
        
        combined_symptom = symptom + " " + " ".join(possible_names)
        funcs, _, _, _ = await asyncio.to_thread(
            candidate_functions, root, combined_symptom, hop=0.5, max_funcs=900, extra_terms=[], expand=False
        )
        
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
                cand_paths = extract_symbolic_paths(cand_source)
            else:
                cand_paths = []
                
            scores[k] = {
                'lexical': lexical,
                'func_name': func_name,
                'llm_paths': llm_paths,
                'cand_paths': cand_paths
            }
            
        raw_scores_dump[idx] = {
            'target_key': target_key,
            'scores': scores
        }
        
    with open('d:/Aeve/raw_scores_l2d_paths.json', 'w') as f:
        json.dump(raw_scores_dump, f, indent=2)
    print("Done! Dumped to raw_scores_l2d_paths.json", flush=True)

if __name__ == '__main__':
    asyncio.run(dump_l2d_scores())
