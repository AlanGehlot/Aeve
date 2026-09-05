import os
import urllib.request
import zipfile
import re
import json
from collections import defaultdict
import shutil

TAG_MAPPINGS = {
    "function": ["@function", "@method", "@function.inner", "@method.inner", "@local.definition.function"],
    "if": ["@conditional", "@conditional.inner", "@conditional.outer"],
    "loop": ["@repeat", "@loop", "@loop.inner", "@loop.outer"],
    "compare": ["@operator", "@binary_expression"], 
    "call": ["@function.call", "@method.call", "@call"],
    "return": ["@keyword.return", "@return", "@return.inner"],
    "assign": ["@assignment", "@assignment.inner", "@local.definition.var"]
}

def download_repo(url, zip_path, extract_dir):
    if not os.path.exists(extract_dir):
        print(f"Downloading {zip_path}...")
        urllib.request.urlretrieve(url, zip_path)
        print("Extracting...")
        with zipfile.ZipFile(zip_path, 'r') as zip_ref:
            zip_ref.extractall(".")
        os.remove(zip_path)

def parse_queries():
    # Download Core Nvim-Treesitter
    download_repo("https://github.com/nvim-treesitter/nvim-treesitter/archive/refs/heads/master.zip", 
                  "nt.zip", "nvim-treesitter-master")
    
    # Download Nvim-Treesitter-TextObjects (which contains the structural if/loop/function boundaries)
    download_repo("https://github.com/nvim-treesitter/nvim-treesitter-textobjects/archive/refs/heads/master.zip", 
                  "nto.zip", "nvim-treesitter-textobjects-master")
    
    dirs_to_check = [
        "nvim-treesitter-master/queries",
        "nvim-treesitter-textobjects-master/queries"
    ]
    
    pattern = re.compile(r'\(([\w_]+)[^\)]*\)\s*(@[\w.]+)')
    
    lang_map = {
        "_doc": "Auto-generated from nvim-treesitter \u0026 nvim-treesitter-textobjects queries.",
        "_comparison_ops": ["==", "!=", "<", "<=", ">", ">=", "===", "!==", "<>"],
        "languages": {}
    }
    
    all_langs = set()
    for d in dirs_to_check:
        if os.path.exists(d):
            all_langs.update([l for l in os.listdir(d) if os.path.isdir(os.path.join(d, l))])
            
    for lang in all_langs:
        lang_dict = defaultdict(set)
        
        for qdir in dirs_to_check:
            lang_dir = os.path.join(qdir, lang)
            if not os.path.exists(lang_dir):
                continue
                
            scm_files = [f for f in os.listdir(lang_dir) if f.endswith(".scm")]
            for scm_file in scm_files:
                with open(os.path.join(lang_dir, scm_file), 'r', encoding='utf-8') as f:
                    content = f.read()
                    matches = pattern.findall(content)
                    for node_name, tag in matches:
                        for concept, valid_tags in TAG_MAPPINGS.items():
                            if tag in valid_tags or any(tag.startswith(vt + ".") for vt in valid_tags):
                                lang_dict[concept].add(node_name)
        
        if any(lang_dict.values()):
            lang_map["languages"][lang] = {k: sorted(list(v)) for k, v in lang_dict.items()}
            
    return lang_map

if __name__ == "__main__":
    result_map = parse_queries()
    out_file = "auto_lang_map.json"
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(result_map, f, indent=2)
    print(f"Successfully generated {out_file} with {len(result_map['languages'])} languages!")
    if "ruby" in result_map["languages"]:
        print("\nSample (Ruby):")
        print(json.dumps(result_map["languages"]["ruby"], indent=2))
