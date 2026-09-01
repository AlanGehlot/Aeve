import sys, json, asyncio, ast, re, os
sys.path.insert(0, 'd:/Aeve')
# Import from local Aeve_web directory
from web_locator import candidate_functions, _web
from advanced_symbolic_scorer import extract_symbolic_paths

dataset = json.load(open('d:/Aeve/Aeve_web/dataset_all.json'))
symptoms = json.load(open('d:/Aeve/Aeve_web/dataset_all_symptoms.json'))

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

async def build_pipeline():
    print("Loading intents...", flush=True)
    symbolic_flows = json.load(open('d:/Aeve/Aeve_web/dataset_all_intents.json'))
    
    print("Building Web Locator...", flush=True)
    root_l2d = 'd:/L2D'
    web_l2d = _web(root_l2d)
    
    root_ln = 'd:/LN'
    web_ln = _web(root_ln)
    
    print("Caching all symbolic paths...", flush=True)
    path_cache = {}
    for web in [web_l2d, web_ln]:
        for filepath in web.files:
            try:
                with open(filepath, 'r', encoding='utf-8') as f:
                    source = f.read()
                tree = ast.parse(source)
                for node in ast.walk(tree):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        code = ast.unparse(node)
                        paths = extract_symbolic_paths(code)
                        path_cache[f"{filepath}::{node.name}"] = paths
            except Exception:
                pass

    raw_scores_dump = {}
    
    print(f"Processing {len(dataset)} cases...", flush=True)
    for idx, case in enumerate(dataset):
        if idx % 10 == 0:
            print(f"Case {idx}/{len(dataset)}...", flush=True)
        
        symptom = symptoms[idx]['symptom']
        target_file_rel = case['file'].split('d:/')[-1].split('/', 1)[-1]
        target_qname = case['qname']
        target_key = f"{target_file_rel}::{target_qname}"
        project = case['project']
        
        sym_flow = next((f for f in symbolic_flows if f['id'] == idx), {})
        llm_code = sym_flow.get('flow_pseudo_code', '')
        possible_names = sym_flow.get('possible_names', [])
        
        llm_code_safe = pre_process_llm_code(llm_code)
        llm_paths = extract_symbolic_paths(llm_code_safe)
        
        combined_symptom = symptom + " " + " ".join(possible_names)
        
        root = root_l2d if project == 'L2D' else root_ln
        web = web_l2d if project == 'L2D' else web_ln
        
        funcs, _, _, _ = await asyncio.to_thread(
            candidate_functions, root, combined_symptom, hop=0.0, max_funcs=100, extra_terms=[], expand=False
        )

        
        # No longer injecting oracle target. If web_locator misses it, it's a true MISS.
        scores = {}
        for k, info in funcs.items():
            path = info['path']
            func_name = info['name'].split('.')[-1]
            lexical = funcs[k].get('score', 0.0)
            
            cache_key = f"{path}::{func_name}"
            cand_paths = path_cache.get(cache_key, [])
                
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
            
    with open('d:/Aeve/Aeve_web/raw_scores_massive.json', 'w') as f:
        json.dump(raw_scores_dump, f)
                
    print("Done! Dumped to raw_scores_massive.json", flush=True)

if __name__ == '__main__':
    asyncio.run(build_pipeline())
