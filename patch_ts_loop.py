import re

with open(r'd:\Aeve\c2e_web.py', 'r', encoding='utf-8') as f:
    content = f.read()

old_loop = '''    for match, _ in cursor.matches(tree.root_node):
        for node, cap_name in match:
            if cap_name == "local.scope":
                scopes.append(node)
            elif cap_name in ("local.definition.function", "local.definition.method", "local.definition.class"):
                defs.append(node)'''

new_loop = '''    for pattern_idx, captures in cursor.matches(tree.root_node):
        for cap_name, nodes in captures.items():
            if not isinstance(nodes, list): nodes = [nodes]
            for node in nodes:
                if cap_name == "local.scope":
                    scopes.append(node)
                elif cap_name in ("local.definition.function", "local.definition.method", "local.definition.class"):
                    defs.append(node)'''

content = content.replace(old_loop, new_loop)

with open(r'd:\Aeve\c2e_web.py', 'w', encoding='utf-8') as f:
    f.write(content)
