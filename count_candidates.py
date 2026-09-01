import sys, json, asyncio
sys.path.insert(0, 'd:/Aeve')
from thinking.web_locator import candidate_functions, _web

cases = json.load(open('d:/Aeve/cases_real.json'))
try:
    expansions = json.load(open('d:/Aeve/subagent_expansions.json'))
except:
    expansions = []

async def count_candidates():
    root = 'd:/ha_core'
    for idx, case in enumerate(cases):
        symptom = case['symptom']
        extra_terms = expansions[idx].get('expanded_words', []) if idx < len(expansions) else []
        combined_symptom = symptom + " " + " ".join(extra_terms)
        
        funcs, _, _, _ = await asyncio.to_thread(
            candidate_functions, root, combined_symptom, hop=0.5, max_funcs=900, extra_terms=[], expand=False
        )
        print(f"Case {idx}: {len(funcs)} candidate functions")

if __name__ == '__main__':
    asyncio.run(count_candidates())
