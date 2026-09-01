import json

data = json.load(open('swe_lite_sample.json', encoding='utf-8'))['rows']
for i, row in enumerate(data):
    r = row['row']
    print(f"[{i}] {r['instance_id']}")
    print(f"Repo: {r['repo']}")
    print(f"Commit: {r['base_commit']}")
    print(f"Issue: {r['problem_statement'][:200]}...")
    print("-" * 50)
