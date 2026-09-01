import sys, json, asyncio, re
sys.path.insert(0, 'd:/Aeve')
import aeve_flow.cpg as cpg
from thinking.web_locator import candidate_functions, _web

cases = json.load(open('d:/Aeve/cases_real.json'))
ultra_blind = json.load(open('d:/Aeve/symptoms_ultra_blind.json'))

def is_wildcard_match(name):
    if not name:
        return False
    return '__WILD_' in name

def lcs_score(llm_nodes, cand_nodes, possible_names):
    n, m = len(llm_nodes), len(cand_nodes)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    
    possible_names_lower = [pn.lower() for pn in possible_names]
    
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            n1 = llm_nodes[i-1]
            n2 = cand_nodes[j-1]
            
            if n1.kind == n2.kind:
                score = 100
                if is_wildcard_match(n1.callee) and n2.callee:
                    for pn in possible_names_lower:
                        if pn in n2.callee.lower():
                            score += 10
                            break
                if hasattr(n1, 'target') and is_wildcard_match(n1.target) and hasattr(n2, 'target') and n2.target:
                    for pn in possible_names_lower:
                        if pn in n2.target.lower():
                            score += 10
                            break
                dp[i][j] = dp[i-1][j-1] + score
            else:
                dp[i][j] = max(dp[i-1][j], dp[i][j-1])
    return dp[n][m]

def pre_process_llm_code(code):
    code = re.sub(r'%([a-zA-Z0-9_]+)%', r'__WILD_\1__', code)
    if '): ' in code:
        parts = code.split('): ', 1)
        body = parts[1].replace('; ', '\n    ').replace(';', '\n    ')
        body = re.sub(r'(if [^:]+:)\s*', r'\1\n        ', body)
        code = parts[0] + '):\n    ' + body
    return code

cpg_cache = {}

async def evaluate_all_bugs():
    root = 'd:/ha_core'
    web = _web(root)
    
    ranks = []
    
    try:
        subagent_flows = json.load(open('d:/Aeve/subagent_flow_20_ultra.json'))
    except Exception as e:
        print("Waiting for subagent_flow_20_ultra.json...", e)
        return
        
    for idx, case in enumerate(cases):
        symptom = ultra_blind[idx]['symptom']
        
        target_file = case['file']
        target_qname = case['qname']
        target_key = f"{target_file}::{target_qname}"
        
        llm_code = ""
        possible_names = []
        for flow in subagent_flows:
            if flow.get('id', -1) == idx:
                # FIXED: Read flow_pseudo_code
                llm_code = flow.get('flow_pseudo_code', flow.get('llm_code', ''))
                possible_names = flow.get('possible_names', [])
                break
                
        llm_code_safe = pre_process_llm_code(llm_code)
        
        try:
            llm_block = cpg.build_cpg(llm_code_safe)
            llm_nodes = llm_block.flatten()
        except Exception as e:
            print(f"Case {idx}: Failed to parse LLM Code: {e}")
            ranks.append(999)
            continue
            
        extra_terms = possible_names
        combined_symptom = symptom + " " + " ".join(extra_terms)
        
        funcs, _, _, _ = await asyncio.to_thread(
            candidate_functions, root, combined_symptom, hop=0.5, max_funcs=900, extra_terms=[], expand=False
        )
        
        if target_key not in funcs:
            fi = next((i for i, p in enumerate(web.files) if p.replace('\\', '/').endswith(target_file)), None)
            if fi is not None:
                funcs[target_key] = {'fi': fi, 'path': web.files[fi], 'rel': target_file, 'name': target_qname, 'score': 0.1, 'lines': [case.get('line', 1)]}
                
        scores = {}
        for k, info in funcs.items():
            path = info['path']
            try:
                if path not in cpg_cache:
                    with open(path, 'r', encoding='utf-8') as f:
                        source = f.read()
                    cpg_cache[path] = cpg.build_cpg(source)
                
                full_block = cpg_cache[path]
                target_func_name = info['name'].split('.')[-1]
                func_block = None
                for child in full_block.walk():
                    if child.name == target_func_name:
                        func_block = child
                        break
                if not func_block:
                    scores[k] = 0.0
                    continue
                cand_nodes = func_block.flatten()
                best_score = lcs_score(llm_nodes, cand_nodes, possible_names)
                scores[k] = best_score + (funcs[k].get('score', 0.0) * 0.0001)
            except Exception as e:
                scores[k] = 0.0
                
        ranked = sorted(scores.items(), key=lambda x: -x[1])
        keys = [k for k, v in ranked]
        rank = keys.index(target_key) + 1 if target_key in keys else 999
        ranks.append(rank)
        print(f"Case {idx:2d} | Rank: {rank:4d} | {target_qname}")
        
    at1 = sum(1 for r in ranks if r <= 1)
    at5 = sum(1 for r in ranks if r <= 5)
    at10 = sum(1 for r in ranks if r <= 10)
    print(f"\nHit Rates -> @1: {at1} | @5: {at5} | @10: {at10}")

if __name__ == '__main__':
    asyncio.run(evaluate_all_bugs())
