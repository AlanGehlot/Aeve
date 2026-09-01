import sys

def patch_bat(path):
    with open(path, 'r', encoding='utf-8') as f:
        content = f.read()

    old_check = 'import fastapi, uvicorn, litellm, webview, instructor, pydantic, tree_sitter, numpy, httpx, cryptography, click, mcp'
    new_check = 'import fastapi, uvicorn, litellm, webview, instructor, pydantic, tree_sitter, numpy, httpx, cryptography, click, mcp, dotenv, websockets, faiss'

    content = content.replace(old_check, new_check)

    with open(path, 'w', encoding='utf-8') as f:
        f.write(content)

patch_bat(r'd:\Aeve\Start Aeve.bat')
print("Done patching bat")
