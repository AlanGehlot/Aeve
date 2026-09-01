import ast
import json
import re

class SymbolicState:
    def __init__(self, variables=None, path_condition=None):
        self.variables = variables or {}
        self.path_condition = path_condition or []
        self.returns = []
        
    def clone(self):
        new_state = SymbolicState(dict(self.variables), list(self.path_condition))
        new_state.returns = list(self.returns)
        return new_state

class SymbolicExecutor:
    def __init__(self):
        self.paths = []

    def evaluate(self, node, state):
        if node is None:
            return "None"
        elif isinstance(node, ast.Name):
            return state.variables.get(node.id, node.id)
        elif isinstance(node, ast.Constant):
            return str(node.value)
        elif isinstance(node, ast.Attribute):
            val = self.evaluate(node.value, state)
            return f"{val}.{node.attr}"
        elif isinstance(node, ast.BinOp):
            left = self.evaluate(node.left, state)
            right = self.evaluate(node.right, state)
            op = type(node.op).__name__
            return f"OP_{op}({left}, {right})"
        elif isinstance(node, ast.Compare):
            left = self.evaluate(node.left, state)
            rights = [self.evaluate(c, state) for c in node.comparators]
            return f"COMPARE({left}, {', '.join(rights)})"
        elif isinstance(node, ast.Call):
            func = self.evaluate(node.func, state)
            args = [self.evaluate(a, state) for a in node.args]
            return f"CALL({func}, {', '.join(args)})"
        elif isinstance(node, ast.UnaryOp):
            operand = self.evaluate(node.operand, state)
            op = type(node.op).__name__
            return f"UNARY_{op}({operand})"
        elif isinstance(node, ast.BoolOp):
            values = [self.evaluate(v, state) for v in node.values]
            op = type(node.op).__name__
            return f"BOOL_{op}({', '.join(values)})"
        elif isinstance(node, ast.Dict):
            return "DICT"
        elif isinstance(node, ast.List):
            return "LIST"
        else:
            return f"UNKNOWN_{type(node).__name__}"

    def execute_stmts(self, stmts, states, in_loop=False):
        current_states = states
        for stmt in stmts:
            next_states = []
            for state in current_states:
                if isinstance(stmt, ast.Assign):
                    val = self.evaluate(stmt.value, state)
                    if in_loop:
                        val = f"LOOP({val})"
                    for target in stmt.targets:
                        if isinstance(target, ast.Name):
                            state.variables[target.id] = val
                        elif isinstance(target, ast.Attribute):
                            obj = self.evaluate(target.value, state)
                            state.variables[f"{obj}.{target.attr}"] = val
                    next_states.append(state)
                
                elif isinstance(stmt, ast.Return):
                    val = self.evaluate(stmt.value, state)
                    state.returns.append(val)
                    self.paths.append(state)
                    
                elif isinstance(stmt, ast.If):
                    cond = self.evaluate(stmt.test, state)
                    
                    true_state = state.clone()
                    true_state.path_condition.append(f"IF({cond})")
                    true_states_out = self.execute_stmts(stmt.body, [true_state], in_loop)
                    
                    false_state = state.clone()
                    false_state.path_condition.append(f"ELSE({cond})")
                    false_states_out = self.execute_stmts(stmt.orelse, [false_state], in_loop)
                    
                    next_states.extend(true_states_out + false_states_out)
                    
                elif isinstance(stmt, (ast.For, ast.While)):
                    loop_states_out = self.execute_stmts(stmt.body, [state], in_loop=True)
                    next_states.extend(loop_states_out)
                    
                elif isinstance(stmt, ast.Expr):
                    self.evaluate(stmt.value, state)
                    next_states.append(state)
                    
                elif isinstance(stmt, ast.Raise):
                    state.returns.append("RAISE")
                    self.paths.append(state)
                    
                else:
                    next_states.append(state)
            current_states = next_states
        return current_states

    def run_function(self, func_node):
        self.paths = []
        initial_state = SymbolicState()
        
        arg_idx = 0
        for arg in func_node.args.args + func_node.args.posonlyargs:
            if arg.arg == 'self':
                initial_state.variables[arg.arg] = "self"
            else:
                initial_state.variables[arg.arg] = f"Arg{arg_idx}"
                arg_idx += 1
                
        final_states = self.execute_stmts(func_node.body, [initial_state])
        for state in final_states:
            if not state.returns:
                state.returns.append("None")
            self.paths.append(state)
            
        return self.paths

def pre_process_llm_code(code):
    code = re.sub(r'%([a-zA-Z0-9_]+)%', r'__WILD_\1__', code)
    if '): ' in code:
        parts = code.split('): ', 1)
        body = parts[1].replace('; ', '\n    ').replace(';', '\n    ')
        body = re.sub(r'(if [^:]+:)\s*', r'\1\n        ', body)
        code = parts[0] + '):\n    ' + body
    return code

def main():
    subagent_flows = json.load(open('d:/Aeve/subagent_flow_19_symbolic.json'))
    
    idx = 19
    print(f"=== CASE {idx} ===")
    
    llm_code = subagent_flows[0]['flow_pseudo_code']
            
    llm_code_safe = pre_process_llm_code(llm_code)
    print("--- LLM GENERATED CODE ---")
    print(llm_code_safe)
    
    llm_tree = ast.parse(llm_code_safe)
    llm_func = [n for n in ast.walk(llm_tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))][0]
    
    llm_executor = SymbolicExecutor()
    llm_paths = llm_executor.run_function(llm_func)
    
    print("\n--- LLM SYMBOLIC PATHS ---")
    for i, path in enumerate(llm_paths):
        cond = " AND ".join(path.path_condition) if path.path_condition else "TRUE"
        print(f"Path {i}:")
        print(f"  Condition: {cond}")
        print(f"  Return   : {path.returns[-1]}")

    print("\n--- CANDIDATE CODE (Concord232Alarm._validate_code) ---")
    with open('d:/ha_core/homeassistant/components/concord232/alarm_control_panel.py', 'r', encoding='utf-8') as f:
        source = f.read()
        
    cand_tree = ast.parse(source)
    cand_func = [n for n in ast.walk(cand_tree) if isinstance(n, ast.FunctionDef) and n.name == '_validate_code'][0]
    
    cand_executor = SymbolicExecutor()
    cand_paths = cand_executor.run_function(cand_func)
    
    print("\n--- CANDIDATE SYMBOLIC PATHS ---")
    for i, path in enumerate(cand_paths):
        cond = " AND ".join(path.path_condition) if path.path_condition else "TRUE"
        print(f"Path {i}:")
        print(f"  Condition: {cond}")
        print(f"  Return   : {path.returns[-1]}")

if __name__ == "__main__":
    main()
