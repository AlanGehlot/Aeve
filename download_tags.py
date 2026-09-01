import os
import urllib.request
import tree_sitter_language_pack as ts

def download_missing_tags():
    langs = ts.SupportedLanguage.__args__
    qdir = "d:/Aeve/aeve_graph/queries"
    
    downloaded = 0
    print(f"Checking {len(langs)} languages...")
    
    for lang in langs:
        tag_file = os.path.join(qdir, f"{lang}-tags.scm")
        if os.path.exists(tag_file):
            continue
            
        # Try multiple URLs
        urls = [
            f"https://raw.githubusercontent.com/tree-sitter/tree-sitter-{lang}/master/queries/tags.scm",
            f"https://raw.githubusercontent.com/tree-sitter/tree-sitter-{lang}/main/queries/tags.scm",
            f"https://raw.githubusercontent.com/nvim-treesitter/nvim-treesitter/master/queries/{lang}/tags.scm"
        ]
        
        success = False
        for url in urls:
            try:
                urllib.request.urlretrieve(url, tag_file)
                success = True
                downloaded += 1
                print(f"Downloaded tags.scm for {lang}!")
                break
            except:
                pass
                
        if not success:
            pass # print(f"Could not find tags.scm for {lang}")
            
    print(f"\nDone! Downloaded {downloaded} new tags.scm files.")

if __name__ == "__main__":
    download_missing_tags()
