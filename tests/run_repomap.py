import os
import sys
sys.path.insert(0, r"D:\aider-main\aider-main")
from aider.repomap import RepoMap
from aider.models import Model
from aider.io import InputOutput
import glob

def main():
    root = r"D:\Aeve"
    io = InputOutput()
    model = Model("gpt-4o")
    rm = RepoMap(map_tokens=100000, root=root, main_model=model, io=io)
    
    files = []
    for dp, dn, fn in os.walk(root):
        if ".git" in dp or ".venv" in dp or "__pycache__" in dp or "tests" in dp:
            continue
        for f in fn:
            if f.endswith(".py"):
                files.append(os.path.join(dp, f))

    cold = rm.get_repo_map(chat_files=[], other_files=files) or ""
    with open(r"D:\Aeve\repomap.txt", "w", encoding="utf-8") as f:
        f.write("=== REPO MAP ===\n")
        f.write(cold)

if __name__ == "__main__":
    main()
