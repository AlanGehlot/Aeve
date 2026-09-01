import sys, json, asyncio, re, ast
import difflib
sys.path.insert(0, 'd:/Aeve')
import aeve_flow.cpg as cpg
from thinking.web_locator import candidate_functions, _web

cases = json.load(open('d:/Aeve/cases_real.json'))
ultra_blind = json.load(open('d:/Aeve/symptoms_ultra_blind.json'))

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
            # Safety limit for path explosion
            if len(current_states) > 20:
                current_states = current_states[:20]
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

def get_dfg_score(llm_paths, cand_paths):
    if not llm_paths or not cand_paths:
        return 0.0
    
    llm_returns = [p.returns[-1] for p in llm_paths if p.returns]
    cand_returns = [p.returns[-1] for p in cand_paths if p.returns]
    
    if not llm_returns or not cand_returns:
        return 0.0
        
    score = 0.0
    for lr in llm_returns:
        best = 0.0
        for cr in cand_returns:
            ratio = difflib.SequenceMatcher(None, lr, cr).ratio()
            if ratio > best:
                best = ratio
        score += best
    return score * 100.0

def is_wildcard_match(name):
    if not name:
        return False
    return '__WILD_' in name

def lcs_score(llm_nodes, cand_nodes, possible_names):
    n, m = len(llm_nodes), len(cand_nodes)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    possible_names_lower = [pn.lower() for pn in possible_names]
    
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            n1 = llm_nodes[i-1]
            n2 = cand_nodes[j-1]
            
            if n1.kind == n2.kind:
                score = 100
                if is_wildcard_match(n1.callee) and n2.callee:
                    for pn in possible_names_lower:
                        if pn in n2.callee.lower():
                            score += 10
                            break
                if hasattr(n1, 'target') and is_wildcard_match(n1.target) and hasattr(n2, 'target') and n2.target:
                    for pn in possible_names_lower:
                        if pn in n2.target.lower():
                            score += 10
                            break
                dp[i][j] = dp[i-1][j-1] + score
            else:
                dp[i][j] = max(dp[i-1][j], dp[i][j-1])
    return dp[n][m]

def pre_process_llm_code(code):
    code = re.sub(r'%([a-zA-Z0-9_]+)%', r'__WILD_\1__', code)
    if '): ' in code:
        parts = code.split('): ', 1)
        body = parts[1].replace('; ', '\n    ').replace(';', '\n    ')
        body = re.sub(r'(if [^:]+:)\s*', r'\1\n        ', body)
        code = parts[0] + '):\n    ' + body
    return code

cpg_cache = {}

async def dump_raw_scores():
    root = 'd:/ha_core'
    web = _web(root)
    
    subagent_flows = json.load(open('d:/Aeve/subagent_flow_20_symbolic.json'))
    
    raw_scores_dump = {}
    
    for idx, case in enumerate(cases):
        symptom = ultra_blind[idx]['symptom']
        target_file = case['file']
        target_qname = case['qname']
        target_key = f"{target_file}::{target_qname}"
        
        print(f"Processing Case {idx}...")
        
        llm_code = ""
        possible_names = []
        for flow in subagent_flows:
            if flow.get('id', -1) == idx:
                llm_code = flow.get('flow_pseudo_code', flow.get('llm_code', ''))
                possible_names = flow.get('possible_names', [])
                break
                
        llm_code_safe = pre_process_llm_code(llm_code)
        
        # Parse CFG
        try:
            llm_block = cpg.build_cpg(llm_code_safe)
            llm_nodes = llm_block.flatten()
        except Exception:
            llm_nodes = []
            
        # Parse DFG
        llm_dfg_paths = []
        try:
            llm_tree = ast.parse(llm_code_safe)
            llm_funcs = [n for n in ast.walk(llm_tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            if llm_funcs:
                exe = SymbolicExecutor()
                llm_dfg_paths = exe.run_function(llm_funcs[0])
        except Exception:
            pass
            
        combined_symptom = symptom + " " + " ".join(possible_names)
        funcs, _, _, _ = await asyncio.to_thread(
            candidate_functions, root, combined_symptom, hop=0.5, max_funcs=900, extra_terms=[], expand=False
        )
        
        if target_key not in funcs:
            fi = next((i for i, p in enumerate(web.files) if p.replace('\\', '/').endswith(target_file)), None)
            if fi is not None:
                funcs[target_key] = {'fi': fi, 'path': web.files[fi], 'rel': target_file, 'name': target_qname, 'score': 0.0, 'lines': [case.get('line', 1)]}
                
        case_scores = {}
        for k, info in funcs.items():
            path = info['path']
            lexical = funcs[k].get('score', 0.0)
            lcs = 0
            dfg = 0.0
            
            try:
                # CFG
                if llm_nodes:
                    if path not in cpg_cache:
                        with open(path, 'r', encoding='utf-8') as f:
                            cpg_cache[path] = cpg.build_cpg(f.read())
                    full_block = cpg_cache[path]
                    target_func_name = info['name'].split('.')[-1]
                    func_block = None
                    for child in full_block.walk():
                        if child.name == target_func_name:
                            func_block = child
                            break
                    if func_block:
                        cand_nodes = func_block.flatten()
                        lcs = lcs_score(llm_nodes, cand_nodes, possible_names)
                        
                # DFG
                if llm_dfg_paths:
                    with open(path, 'r', encoding='utf-8') as f:
                        source = f.read()
                    cand_tree = ast.parse(source)
                    target_func_name = info['name'].split('.')[-1]
                    cand_funcs = [n for n in ast.walk(cand_tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == target_func_name]
                    if cand_funcs:
                        exe = SymbolicExecutor()
                        cand_dfg_paths = exe.run_function(cand_funcs[0])
                        dfg = get_dfg_score(llm_dfg_paths, cand_dfg_paths)
            except Exception:
                pass
                
            case_scores[k] = {
                'lexical': lexical,
                'lcs': lcs,
                'dfg': dfg
            }
            
        raw_scores_dump[idx] = {
            'target_key': target_key,
            'scores': case_scores
        }
        
    with open('d:/Aeve/raw_scores_3d.json', 'w') as f:
        json.dump(raw_scores_dump, f, indent=2)
    print("Done! Dumped to raw_scores_3d.json")

if __name__ == '__main__':
    asyncio.run(dump_raw_scores())
