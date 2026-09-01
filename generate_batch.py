import os, json
exercises_dir = r'D:\Aeve\bench_repos\benchmark\tmp.benchmarks\exercism\python\exercises\practice'
exercises = sorted([e for e in os.listdir(exercises_dir) if os.path.isdir(os.path.join(exercises_dir, e))])
subagents = []
for ex in exercises[:20]: # First 20
    path = os.path.join(exercises_dir, ex)
    py_file = os.path.join(path, f"{ex.replace('-', '_')}.py")
    inst_file = os.path.join(path, '.docs', 'instructions.md')
    try:
        with open(inst_file, encoding='utf-8') as f: inst = f.read()
        subagents.append({
            'TypeName': 'aeve_benchmark_agent',
            'Role': f'Aeve {ex}',
            'Prompt': f'Problem: {ex}\nFile to edit: {py_file}\n\nInstructions:\n{inst}'
        })
    except Exception as e: 
        print(f"Error {ex}: {e}")
with open('batch.json', 'w', encoding='utf-8') as f: json.dump(subagents, f, indent=2)
