import os, ast, random, json

random.seed(101)

def extract_functions(root_dir, project_name):
    funcs = []
    for root, dirs, files in os.walk(root_dir):
        if any(x in root for x in ['.aeve', '__pycache__', '.aider', 'test', 'tests']): continue
        for f in files:
            if f.endswith('.py') and not f.startswith('test_'):
                path = os.path.join(root, f)
                try:
                    with open(path, 'r', encoding='utf-8') as file:
                        source = file.read()
                    tree = ast.parse(source)
                    for node in ast.walk(tree):
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith('__'):
                            # Only take functions with at least some logic (more than just a return)
                            if len(node.body) > 2:
                                code = ast.unparse(node)
                                funcs.append({
                                    'project': project_name,
                                    'file': path.replace('\\', '/'),
                                    'qname': node.name,
                                    'code': code
                                })
                except Exception:
                    pass
    return funcs

print("Extracting from L2D...")
l2d_funcs = extract_functions('d:/L2D', 'L2D')
print("Extracting from LN...")
ln_funcs = extract_functions('d:/LN', 'LN')

all_funcs = l2d_funcs + ln_funcs
print(f"Found {len(all_funcs)} viable functions.")

# We need up to 350 functions. If we have less, we take what we have.
target_size = min(350, len(all_funcs))
chosen = random.sample(all_funcs, target_size)

# Split 85% Train, 15% Test
split_idx = int(target_size * 0.85)
train_set = chosen[:split_idx]
test_set = chosen[split_idx:]

with open('d:/Aeve/Aeve_web/dataset_train.json', 'w') as f:
    json.dump(train_set, f, indent=2)
with open('d:/Aeve/Aeve_web/dataset_test.json', 'w') as f:
    json.dump(test_set, f, indent=2)

print(f"Dataset Built! Train: {len(train_set)}, Test: {len(test_set)}")
