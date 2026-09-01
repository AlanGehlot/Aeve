import os
import re

with open(r'd:\Aeve\c2e_web.py', 'r', encoding='utf-8') as f:
    content = f.read()

polyglot_code = '''
def polyglot_func_map(src, path=None):
    \"\"\"{line index (0-based): innermost def/class name} using tree-sitter.\"\"\"
    if not src: return {}
    fallback = func_map(src)
    if not path: return fallback
    
    ext = os.path.splitext(path)[1].lower()
    ext_to_lang = {
        '.py': 'python', '.js': 'javascript', '.jsx': 'javascript',
        '.ts': 'typescript', '.tsx': 'tsx', '.c': 'c', '.h': 'c',
        '.cpp': 'cpp', '.hpp': 'cpp', '.cc': 'cpp', '.cxx': 'cpp',
        '.java': 'java', '.go': 'go', '.rs': 'rust', '.rb': 'ruby', '.php': 'php',
        '.cs': 'c_sharp', '.swift': 'swift', '.kt': 'kotlin'
    }
    lang = ext_to_lang.get(ext)
    if not lang: return fallback
        
    try:
        import tree_sitter
        import tree_sitter_language_pack as tslp
        parser = tslp.get_parser(lang)
    except Exception:
        return fallback
        
    here = os.path.dirname(os.path.abspath(__file__))
    qdir = None
    for base in (here, os.path.dirname(here)):
        for name in os.listdir(base) if os.path.isdir(base) else []:
            if "treesitter" in name.lower().replace("-", "") and "textobjects" not in name:
                q = os.path.join(base, name, "queries")
                if os.path.isdir(q):
                    qdir = q; break
        if qdir: break
        q = os.path.join(base, "queries")
        if os.path.isdir(q): qdir = q; break
            
    if not qdir: return fallback
    scm_path = os.path.join(qdir, lang, "locals.scm")
    if not os.path.isfile(scm_path): return fallback
        
    try:
        scm_text = open(scm_path, encoding='utf-8', errors='ignore').read()
        query = tree_sitter.Query(tslp.get_language(lang), scm_text)
    except Exception:
        return fallback
        
    text = "\\n".join(src).encode('utf-8')
    try:
        tree = parser.parse(text)
        cursor = tree_sitter.QueryCursor(query)
    except Exception:
        return fallback
    
    scopes = []
    defs = []
    
    for match, _ in cursor.matches(tree.root_node):
        for node, cap_name in match:
            if cap_name == "local.scope":
                scopes.append(node)
            elif cap_name in ("local.definition.function", "local.definition.method", "local.definition.class"):
                defs.append(node)
                
    if not defs: return fallback
        
    def_to_scope = {}
    for d_node in defs:
        best_scope = None
        best_len = float('inf')
        for s_node in scopes:
            if s_node.start_byte <= d_node.start_byte and s_node.end_byte >= d_node.end_byte:
                s_len = s_node.end_byte - s_node.start_byte
                if s_len < best_len:
                    best_len = s_len
                    best_scope = s_node
        if best_scope:
            def_to_scope[d_node] = best_scope
        else:
            def_to_scope[d_node] = d_node.parent if d_node.parent else d_node
            
    m = {}
    sorted_defs = sorted(def_to_scope.keys(), key=lambda x: def_to_scope[x].end_byte - def_to_scope[x].start_byte, reverse=True)
    
    for d_node in sorted_defs:
        s_node = def_to_scope[d_node]
        name = d_node.text.decode('utf-8', errors='ignore')
        start_line = s_node.start_point[0]
        end_line = s_node.end_point[0]
        for i in range(start_line, end_line + 1):
            m[i] = name
            
    for i in range(len(src)):
        if i not in m:
            m[i] = ""
            
    return m

def func_map(src):
'''

if 'def polyglot_func_map' not in content:
    content = content.replace('def func_map(src):', polyglot_code)

old_func_of = '''        m = func_map(src)
        self._funcmap[fi] = m'''

new_func_of = '''        m = polyglot_func_map(src, self.files[fi])
        self._funcmap[fi] = m'''

content = content.replace(old_func_of, new_func_of)

with open(r'd:\Aeve\c2e_web.py', 'w', encoding='utf-8') as f:
    f.write(content)

print("Injected polyglot_func_map into c2e_web.py")
