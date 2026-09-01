import sys, json
sys.path.insert(0, 'd:/Aeve')
import aeve_flow.cpg as cpg
import re

ultra_blind = json.load(open('d:/Aeve/symptoms_ultra_blind.json'))
subagent_flows = json.load(open('d:/Aeve/subagent_flow_20_ultra.json'))

def pre_process_llm_code(code):
    # 1. Replace wildcards
    code = re.sub(r'%([a-zA-Z0-9_]+)%', r'__WILD_\1__', code)
    # 2. Fix 1-line python spaghetti (semicolons to newlines + indent)
    # Be careful not to break the first def line
    if '): ' in code:
        parts = code.split('): ', 1)
        body = parts[1].replace('; ', '\n    ').replace(';', '\n    ')
        # also replace 'if ...: ' with 'if ...:\n        '
        body = re.sub(r'(if [^:]+:)\s*', r'\1\n        ', body)
        code = parts[0] + '):\n    ' + body
    return code

idx = 18 # wallbox
llm_code = ""
for flow in subagent_flows:
    if flow.get('id', -1) == idx:
        llm_code = flow.get('flow_pseudo_code', '')
        break

llm_code_safe = pre_process_llm_code(llm_code)
print("=== LLM SOURCE ===")
print(llm_code_safe)

llm_block = cpg.build_cpg(llm_code_safe)
print("\n=== LLM NODES ===")
for node in llm_block.flatten():
    print(f"{node.kind} | callee: {getattr(node, 'callee', '')} | target: {getattr(node, 'target', '')}")

print("\n=== CANDIDATE NODES (wallbox async_setup_entry) ===")
with open('d:/ha_core/homeassistant/components/wallbox/__init__.py', 'r', encoding='utf-8') as f:
    source = f.read()
    
full_block = cpg.build_cpg(source)
func_block = None
for child in full_block.walk():
    if child.name == 'async_setup_entry':
        func_block = child
        break

if func_block:
    for node in func_block.flatten():
        print(f"{node.kind} | callee: {getattr(node, 'callee', '')} | target: {getattr(node, 'target', '')}")
