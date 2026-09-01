import ast
import difflib
from collections import defaultdict

class SymbolicExecutor:
    def __init__(self):
        self.paths = []

    def evaluate(self, node, state):
        if not self.paths:
            self.paths.append([])
            
        # VERY IMPORTANT: Prevent exponential path explosion on massive functions
        if len(self.paths) > 100:
            self.paths = self.paths[:100]
            
        if node is None:
            return "None"
        elif isinstance(node, ast.Name):
            return state.variables.get(node.id, f"VAR({node.id})")
        elif isinstance(node, ast.Constant):
            return f"CONST({node.value})"
        elif isinstance(node, ast.Attribute):
            val = self.evaluate(node.value, state)
            return f"ATTR({val}, {node.attr})"
        elif isinstance(node, ast.BinOp):
            left = self.evaluate(node.left, state)
            right = self.evaluate(node.right, state)
            op = type(node.op).__name__
            return f"ARITHMETIC({op}, {left}, {right})"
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
            return f"UNARY({op}, {operand})"
        elif isinstance(node, ast.BoolOp):
            values = [self.evaluate(v, state) for v in node.values]
            op = type(node.op).__name__
            return f"BOOL({op}, {', '.join(values)})"
        else:
            return "UNKNOWN"

    def execute_stmts(self, stmts, states, path_ops):
        current_states = states
        for stmt in stmts:
            next_states = []
            for state, ops in current_states:
                if isinstance(stmt, ast.Assign):
                    val = self.evaluate(stmt.value, state)
                    for target in stmt.targets:
                        if isinstance(target, ast.Name):
                            new_state = state.copy()
                            new_state.variables[target.id] = val
                            next_states.append((new_state, ops + [('ASSIGN', val)]))
                elif isinstance(stmt, ast.Expr):
                    val = self.evaluate(stmt.value, state)
                    next_states.append((state, ops + [('EXPR', val)]))
                elif isinstance(stmt, ast.Return):
                    val = self.evaluate(stmt.value, state) if stmt.value else "None"
                    next_states.append((state, ops + [('RETURN', val)]))
                elif isinstance(stmt, ast.If):
                    cond = self.evaluate(stmt.test, state)
                    
                    # True branch
                    true_states = self.execute_stmts(stmt.body, [(state.copy(), ops + [('BRANCH_TRUE', cond)])], [])
                    # False branch
                    if stmt.orelse:
                        false_states = self.execute_stmts(stmt.orelse, [(state.copy(), ops + [('BRANCH_FALSE', cond)])], [])
                    else:
                        false_states = [(state.copy(), ops + [('BRANCH_FALSE', cond)])]
                        
                    next_states.extend(true_states + false_states)
                elif isinstance(stmt, (ast.For, ast.While)):
                    next_states.extend(self.execute_stmts(stmt.body, [(state.copy(), ops + [('LOOP_BODY', '...')])], []))
                    next_states.append((state.copy(), ops + [('LOOP_END', '...')]))
                elif isinstance(stmt, ast.Raise):
                    next_states.append((state, ops + [('RAISE', '...')]))
                else:
                    next_states.append((state, ops))
            current_states = next_states
            if len(current_states) > 50:
                current_states = current_states[:50]
        return current_states

class State:
    def __init__(self):
        self.variables = {}
        
    def copy(self):
        s = State()
        s.variables = self.variables.copy()
        return s

def extract_symbolic_paths(source_code):
    try:
        tree = ast.parse(source_code)
        executor = SymbolicExecutor()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                initial_state = State()
                for arg in node.args.args:
                    initial_state.variables[arg.arg] = f"VAR({arg.arg})"
                final_states = executor.execute_stmts(node.body, [(initial_state, [])], [])
                return [ops for state, ops in final_states]
        return []
    except Exception:
        return []

def unify_variables(str1, str2):
    """
    Very Smart Swapper (Isomorphic Unification)
    Replaces variables with generic tokens to see if the equations match structurally.
    """
    import re
    def abstract_vars(s):
        var_map = {}
        counter = 0
        def repl(match):
            nonlocal counter
            v = match.group(1)
            if v not in var_map:
                var_map[v] = f"X{counter}"
                counter += 1
            return f"VAR({var_map[v]})"
        return re.sub(r'VAR\(([^)]+)\)', repl, str(s))
    
    # Also abstract away specific function names in CALLs to match generics
    def abstract_calls(s):
        call_map = {}
        counter = 0
        def repl(match):
            nonlocal counter
            f = match.group(1)
            if f not in call_map:
                call_map[f] = f"FUNC{counter}"
                counter += 1
            return f"CALL({call_map[f]}"
        return re.sub(r'CALL\(([^,]+)', repl, str(s))
        
    return abstract_calls(abstract_vars(str1)) == abstract_calls(abstract_vars(str2))

def score_structural_signatures(llm_paths, cand_paths, op_weights):
    if not llm_paths or not cand_paths:
        return 0.0
        
    total_score = 0.0
    for l_path in llm_paths:
        best_path_score = 0.0
        
        # Strip exact variables, keep only operation types for alignment
        l_types = [op[0] for op in l_path]
        
        for c_path in cand_paths:
            c_types = [op[0] for op in c_path]
            
            matcher = difflib.SequenceMatcher(None, l_types, c_types)
            path_score = 0.0
            
            for tag, i1, i2, j1, j2 in matcher.get_opcodes():
                if tag == 'equal':
                    for k in range(i2 - i1):
                        l_op = l_path[i1 + k]
                        c_op = c_path[j1 + k]
                        op_type = l_op[0]
                        
                        # Add base points for matching operation structure
                        base_pts = op_weights.get(op_type, 10)
                        
                        # Add bonus points if the mathematical equation unifies!
                        if unify_variables(l_op[1], c_op[1]):
                            path_score += (base_pts * 2.0)  # Double points for isomorphic match!
                        else:
                            path_score += base_pts
                            
                elif tag == 'insert':
                    for k in range(j2 - j1):
                        op_type = c_path[j1 + k][0]
                        if 'LOOP' in op_type or 'BRANCH' in op_type:
                            path_score -= op_weights.get('PENALTY_BIG', 5)
                        else:
                            path_score -= op_weights.get('PENALTY_SMALL', 1)
                            
                elif tag == 'delete':
                    for k in range(i2 - i1):
                        path_score -= op_weights.get('PENALTY_MISSING', 2)
                        
            if path_score > best_path_score:
                best_path_score = path_score
                
        total_score += best_path_score
        
    return max(0.0, total_score)


# --------------------------------------------------------------------------- #
# RESTORED. `pipeline_signatures.py` imports this and it was not here, so that
# script raised ImportError, `raw_scores_all_features.json` could not be
# regenerated, and `tune_all_weights.py` -- which reads that file -- had no way
# to be re-run. The chain was dead, silently, because nothing calls it on a
# normal run.
#
# It is implemented on top of `rank/symbolic.py` rather than on the executor
# above, so this file no longer contains a second, divergent notion of what a
# function's structure is. The vocabulary is the coarse one `tune_all_weights`
# already prices (`BRANCH`, `LOOP`, `CALL`, ...), not `rank`'s finer kinds.
#
# `rank/` supersedes this whole module. This exists so the older pipeline can
# still be run for comparison, not because it is the recommended path.
_COARSE = {
    "BRANCH_TRUE": "BRANCH", "BRANCH_FALSE": "BRANCH",
    "LOOP_BODY": "LOOP", "LOOP_EMPTY": "LOOP",
    "RETURN": "RETURN", "RAISE": "RAISE", "CALL": "CALL",
    "ASSIGN": "ASSIGN", "AUGASSIGN": "ARITHMETIC",
    "TRY": "TRY", "EXCEPT": "EXCEPT", "FINALLY": "FINALLY",
    "WITH": "WITH", "EXPR": "EXPR", "ASSERT": "COMPARE",
}


def get_structural_signature(source_code, func_name=None):
    """Source of one function -> a flat list of coarse operation names.

    The longest path is used. A function's signature has to be ONE sequence for
    `difflib` to align it, and the longest path is the one that exercises the
    most of the function; taking the first would make the signature depend on
    the order branches happen to be written in.
    """
    import os
    import sys
    _here = os.path.dirname(os.path.abspath(__file__))
    if _here not in sys.path:
        sys.path.insert(0, _here)
    try:
        from rank import symbolic as _S
    except Exception:                                         # noqa: BLE001
        _rank = os.path.join(_here, "rank")
        if _rank not in sys.path:
            sys.path.insert(0, _rank)
        import symbolic as _S                                 # type: ignore

    paths = _S.paths_of_source(source_code or "", func_name)
    if not paths:
        return []
    best = max(paths, key=len)
    out = []
    for kind, _strict, iso in best:
        name = _COARSE.get(kind)
        if name == "ASSIGN" and iso.startswith("ARITH("):
            name = "ARITHMETIC"
        elif name in ("BRANCH", "EXPR") and iso.startswith("COMPARE("):
            name = "COMPARE" if name == "EXPR" else name
        if name:
            out.append(name)
    return out
