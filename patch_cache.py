import re

with open(r'd:\Aeve\c2e_web.py', 'r', encoding='utf-8') as f:
    content = f.read()

old_func = '''def polyglot_func_map(src, path=None):
    """{line index (0-based): innermost def/class name} using tree-sitter."""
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
    
    scopes = []'''

new_func = '''_TS_CACHE = {}

def get_ts_query(lang):
    if lang in _TS_CACHE: return _TS_CACHE[lang]
    try:
        import tree_sitter
        import tree_sitter_language_pack as tslp
        parser = tslp.get_parser(lang)
    except Exception:
        _TS_CACHE[lang] = None
        return None
        
    import os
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
            
    if not qdir: 
        _TS_CACHE[lang] = None
        return None
        
    scm_path = os.path.join(qdir, lang, "locals.scm")
    if not os.path.isfile(scm_path): 
        _TS_CACHE[lang] = None
        return None
        
    try:
        scm_text = open(scm_path, encoding='utf-8', errors='ignore').read()
        query = tree_sitter.Query(tslp.get_language(lang), scm_text)
        _TS_CACHE[lang] = (parser, query)
        return _TS_CACHE[lang]
    except Exception:
        _TS_CACHE[lang] = None
        return None

def polyglot_func_map(src, path=None):
    """{line index (0-based): innermost def/class name} using tree-sitter."""
    if not src: return {}
    fallback = func_map(src)
    if not path: return fallback
    
    import os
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
        
    ts_data = get_ts_query(lang)
    if not ts_data: return fallback
    parser, query = ts_data
        
    text = "\\n".join(src).encode('utf-8')
    try:
        import tree_sitter
        tree = parser.parse(text)
        cursor = tree_sitter.QueryCursor(query)
    except Exception:
        return fallback
    
    scopes = []'''

if 'def get_ts_query' not in content:
    content = content.replace(old_func, new_func)

with open(r'd:\Aeve\c2e_web.py', 'w', encoding='utf-8') as f:
    f.write(content)
