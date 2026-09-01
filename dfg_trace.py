import sys, json, re
sys.path.insert(0, 'd:/Aeve')
import aeve_flow.cpg as cpg

def get_variable_traces(block):
    traces = {}
    nodes_by_line = {n.line: n for n in block.flatten()}
    
    for var_name, var_node in block.variables.items():
        trace = []
        for use_line in var_node.uses:
            if use_line in nodes_by_line:
                n = nodes_by_line[use_line]
                action = n.kind
                if n.kind == "call":
                    action = f"CALL({getattr(n, 'callee', '')})"
                elif n.kind == "compare":
                    action = f"COMPARE"
                elif n.kind == "assign":
                    action = f"ASSIGN({getattr(n, 'target', '')})"
                elif n.kind == "branch":
                    action = f"BRANCH"
                elif n.kind == "return":
                    action = f"RETURN"
                trace.append(action)
        traces[var_name] = " -> ".join(trace)
    return traces

def debug_case_19():
    ultra_blind = json.load(open('d:/Aeve/symptoms_ultra_blind.json'))
    subagent_flows = json.load(open('d:/Aeve/subagent_flow_20_ultra.json'))
    
    idx = 19
    symptom = ultra_blind[idx]['symptom']
    print(f"Symptom: {symptom}")
    
    llm_code = ""
    for flow in subagent_flows:
        if flow.get('id', -1) == idx:
            llm_code = flow.get('flow_pseudo_code', '')
            break
            
    code = re.sub(r'%([a-zA-Z0-9_]+)%', r'__WILD_\1__', llm_code)
    if '): ' in code:
        parts = code.split('): ', 1)
        body = parts[1].replace('; ', '\n    ').replace(';', '\n    ')
        body = re.sub(r'(if [^:]+:)\s*', r'\1\n        ', body)
        code = parts[0] + '):\n    ' + body
        
    full_llm_block = cpg.build_cpg(code)
    llm_block = full_llm_block.children[0] if full_llm_block.children else full_llm_block
    
    print("\n=== LLM VARIABLE TRACES ===")
    llm_traces = get_variable_traces(llm_block)
    for var, trace in llm_traces.items():
        print(f"Var '{var}': {trace}")
        
    print("\n=== CANDIDATE VARIABLE TRACES (Concord232Alarm._validate_code) ===")
    with open('d:/ha_core/homeassistant/components/concord232/alarm_control_panel.py', 'r', encoding='utf-8') as f:
        source = f.read()
        
    full_block = cpg.build_cpg(source)
    func_block = None
    for child in full_block.walk():
        if child.name == '_validate_code':
            func_block = child
            break
            
    if func_block:
        cand_traces = get_variable_traces(func_block)
        for var, trace in cand_traces.items():
            print(f"Var '{var}': {trace}")

if __name__ == "__main__":
    debug_case_19()
