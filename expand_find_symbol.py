import os
import json
import shutil

def expand_find_symbol():
    qdir = "d:/Aeve/aeve_graph/queries"
    ts_master = "d:/Aeve/nvim-treesitter-master/queries"
    
    if not os.path.exists(ts_master):
        print("nvim-treesitter-master/queries not found. Run generate_lang_map.py to download it.")
        return
        
    langs = [d for d in os.listdir(ts_master) if os.path.isdir(os.path.join(ts_master, d))]
    added = 0
    
    for lang in langs:
        tags_src = os.path.join(ts_master, lang, "tags.scm")
        locals_src = os.path.join(ts_master, lang, "locals.scm")
        
        tags_dest = os.path.join(qdir, f"{lang}-tags.scm")
        rels_dest = os.path.join(qdir, f"{lang}-relations.scm")
        
        if os.path.exists(tags_src) and not os.path.exists(tags_dest):
            shutil.copy2(tags_src, tags_dest)
            added += 1
            
        if os.path.exists(locals_src) and not os.path.exists(rels_dest):
            shutil.copy2(locals_src, rels_dest)
            
    print(f"Successfully copied Neovim scheme files to expand find_symbol to {len(langs)} languages! (Added {added} new languages)")

if __name__ == "__main__":
    expand_find_symbol()
