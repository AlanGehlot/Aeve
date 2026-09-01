import sys, json, asyncio
sys.path.insert(0, 'd:/Aeve')
import aeve_flow.cpg as cpg
from thinking.web_locator import candidate_functions, _web

# We are testing Case 0 (gios boolean flipped)
symptom = "async setup entry on my gios always reports off. It never shows as enabled no matter what I do."
target_file = "homeassistant/components/gios/__init__.py"
target_qname = "async_setup_entry"
target_key = f"{target_file}::{target_qname}"

def lcs_score(llm_nodes, cand_nodes):
    n, m = len(llm_nodes), len(cand_nodes)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            n1 = llm_nodes[i-1]
            n2 = cand_nodes[j-1]
            
            if n1.kind == n2.kind:
                score = 100 # PRIMARY: Flow sequence match
                
                # SECONDARY: Name matching
                if n1.callee and n2.callee and (n1.callee.lower() in n2.callee.lower() or n2.callee.lower() in n1.callee.lower()):
                    score += 10
                if hasattr(n1, 'target') and hasattr(n2, 'target') and n1.target and n2.target and (n1.target.lower() in n2.target.lower() or n2.target.lower() in n1.target.lower()):
                    score += 10
                    
                dp[i][j] = dp[i-1][j-1] + score
            else:
                dp[i][j] = max(dp[i-1][j], dp[i][j-1])
                
    return dp[n][m]

async def evaluate_single_bug():
    root = 'd:/ha_core'
    web = _web(root)
    
    try:
        sub_data = json.load(open('d:/Aeve/subagent_flow_0.json'))
        llm_code = sub_data['llm_code']
        keywords = sub_data['keywords']
    except:
        return
    
    try:
        llm_block = cpg.build_cpg(llm_code)
        llm_nodes = llm_block.flatten()
    except Exception as e:
        return
    
    combined_symptom = symptom + " " + " ".join(keywords)
    print("Fetching candidates...")
    funcs, _, _, _ = await asyncio.to_thread(
        candidate_functions, root, combined_symptom, hop=0.5, max_funcs=900, extra_terms=[], expand=False
    )
    
    if target_key not in funcs:
        fi = next((i for i, p in enumerate(web.files) if p.replace('\\', '/').endswith(target_file)), None)
        if fi is not None:
            funcs[target_key] = {'fi': fi, 'path': web.files[fi], 'rel': target_file, 'name': target_qname, 'score': 0.1, 'lines': [63]}
            
    scores = {}
    
    for k, info in funcs.items():
        try:
            with open(info['path'], 'r', encoding='utf-8') as f:
                source = f.read()
            
            # 1. Parse the ENTIRE file so we don't get AST errors
            full_block = cpg.build_cpg(source)
            
            # 2. Extract ONLY the candidate function's scope block!
            target_func_name = info['name'].split('.')[-1]
            func_block = None
            for child in full_block.walk():
                if child.name == target_func_name:
                    func_block = child
                    break
                    
            if not func_block:
                scores[k] = 0.0
                continue
                
            # 3. Compare the LLM's sequence with the candidate FUNCTION's sequence
            cand_nodes = func_block.flatten()
            best_score = lcs_score(llm_nodes, cand_nodes)
                
            # Length penalty to prevent big functions from hoarding matches
            length_penalty = max(1.0, len(cand_nodes) / 20.0)
            scores[k] = (best_score / length_penalty) + (funcs[k].get('score', 0.0) * 0.0001)
        except Exception as e:
            scores[k] = 0.0
            
    # Rank
    ranked = sorted(scores.items(), key=lambda x: -x[1])
    keys = [k for k, v in ranked]
    rank = keys.index(target_key) + 1 if target_key in keys else 999
    
    print(f"\nTarget Bug: {target_key}")
    print(f"Rank: {rank} out of {len(funcs)}")
    
    print("\n--- TOP 5 RANKED CANDIDATES (FULL FUNCTION FLOW) ---")
    for k, v in ranked[:5]:
        marker = " <--- TRUE BUG!" if k == target_key else ""
        print(f"[{v:7.2f}] {k}{marker}")

if __name__ == '__main__':
    asyncio.run(evaluate_single_bug())
