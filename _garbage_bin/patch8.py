import sys

def patch_mcp(path):
    with open(path, 'r', encoding='utf-8') as f:
        content = f.read()

    old_code = '''    def connect(self, command: str, args: List[str] = None, env: Dict[str, str] = None):
        """
        Registers an MCP server via stdio.'''

    new_code = '''    def connect(self, command: str, args: List[str] = None, env: Dict[str, str] = None):
        """
        Registers an MCP server via stdio.
        """
        import shutil
        import sys as _sys
        if _sys.platform == "win32":
            resolved = shutil.which(command)
            if resolved:
                command = resolved
'''

    content = content.replace(old_code, new_code)
    
    with open(path, 'w', encoding='utf-8') as f:
        f.write(content)

patch_mcp(r'd:\Aeve\thinking\mcp_client.py')
patch_mcp(r'd:\Aeve\thinking\mcp_client_patched.py')
print("Done patching MCP client")
