import os, ast, random, json
random.seed(99) # different seed for new targets
funcs = []
for root, dirs, files in os.walk('d:/L2D'):
    if any(x in root for x in ['.aeve', '__pycache__', '.aider', 'test']): continue
    for f in files:
        if f.endswith('.py') and not f.startswith('test_'):
            path = os.path.join(root, f)
            try:
                tree = ast.parse(open(path, 'r', encoding='utf-8').read())
                for node in ast.walk(tree):
                    if isinstance(node, ast.FunctionDef) and not node.name.startswith('__'):
                        funcs.append({'file': path.replace('\\', '/'), 'qname': node.name})
            except: pass
chosen = random.sample(funcs, 20)
json.dump(chosen, open('d:/Aeve/cases_l2d_hard.json', 'w'), indent=2)
for i, c in enumerate(chosen):
    print(f"{i:2d}: {c['qname']} in {c['file'].split('d:/L2D/')[-1]}")
