import sys, json, asyncio
sys.path.insert(0, 'd:/Aeve')
import aeve_flow.cpg as cpg
from aeve_flow.overlap import overlap, VALUE_DIVERGENCE, OK
from thinking.web_locator import candidate_functions, _web
from aeve_flow.intent import Intent, Expectation

async def evaluate_single_bug():
    # Case 0 setup
    symptom = "async setup entry on my gios always reports off. It never shows as enabled no matter what I do."
    target_file = "homeassistant/components/gios/__init__.py"
    target_qname = "async_setup_entry"
    target_key = f"{target_file}::{target_qname}"
    
    # 1. LLM Intent (Simulated perfectly for this bug)
    # The LLM outputs this structured CPG Expectation:
    intent = Intent(
        requirement="async setup entry should return True",
        language="python",
        expectations=[
            Expectation(
                id="return-true",
                kind="return",
                match={"scope": target_qname}, # Enforce it's inside the function
                expect={"value": "True"},      # Expect it to return True
                severity="logic"
            )
        ]
    )
    
    # We will also use the keywords for Phase 1
    keywords = ["gios", "async_setup_entry", "return", "True", "False", "setup"]
    
    root = 'd:/ha_core'
    web = _web(root)
    
    # 2. Retrieval
    combined_symptom = symptom + " " + " ".join(keywords)
    print("Fetching candidates...")
    funcs, _, _, _ = await asyncio.to_thread(
        candidate_functions, root, combined_symptom, hop=0.5, max_funcs=900, extra_terms=[], expand=False
    )
    
    print(f"Total candidates retrieved: {len(funcs)}")
    if target_key not in funcs:
        print("WARNING: Lexical engine missed the true bug. Injecting to verify Phase 3 Ranking.")
        fi = next((i for i, p in enumerate(web.files) if p.replace('\\', '/').endswith(target_file)), None)
        if fi is not None:
            # We must provide 'lines' for the +3/-3 logic. The true bug is at line 63.
            funcs[target_key] = {'fi': fi, 'path': web.files[fi], 'rel': target_file, 'name': target_qname, 'score': 0.1, 'lines': [63]}
            
    # 3. CPG Parsing + Overlap (+3 / -3 lines around candidates)
    scores = {}
    
    for k, info in funcs.items():
        try:
            with open(info['path'], 'r', encoding='utf-8') as f:
                source = f.read()
            
            # Parse the entire file into a CPG
            block = cpg.build_cpg(source)
            all_constructs = block.flatten()
            
            best_score = 0
            
            # The user requested: overlap with lines +3 -3
            for candidate_line in info['lines']:
                # Filter CPG constructs to just the window around the lexical hit
                window_constructs = [
                    c for c in all_constructs 
                    if candidate_line - 3 <= c.line <= candidate_line + 3
                ]
                
                # Run the overlap engine on just this window
                report = overlap(intent, window_constructs)
                
                window_score = 0
                for finding in report.findings:
                    if finding.verdict == VALUE_DIVERGENCE:
                        window_score += 100
                    elif finding.verdict == OK:
                        window_score += 50
                        
                best_score = max(best_score, window_score)
                
            scores[k] = best_score + (funcs[k].get('score', 0.0) * 0.0001)
        except Exception as e:
            scores[k] = 0.0
            
    # 4. Rank
    ranked = sorted(scores.items(), key=lambda x: -x[1])
    keys = [k for k, v in ranked]
    rank = keys.index(target_key) + 1 if target_key in keys else 999
    
    print(f"\nTarget Bug: {target_key}")
    print(f"Rank: {rank} out of {len(funcs)}")
    
    # Print the top 5
    print("\n--- TOP 5 RANKED CANDIDATES (+3/-3 CPG OVERLAP) ---")
    for k, v in ranked[:5]:
        marker = " <--- TRUE BUG!" if k == target_key else ""
        print(f"[{v:7.2f}] {k}{marker}")

if __name__ == '__main__':
    asyncio.run(evaluate_single_bug())
