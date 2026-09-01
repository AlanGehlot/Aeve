import sys

def fix_file(path):
    with open(path, 'r', encoding='utf-8') as f:
        content = f.read()

    broken = '''    def connect(self, command: str, args: List[str] = None, env: Dict[str, str] = None):
        """
        Registers an MCP server via stdio.
        """
        import shutil
        import sys as _sys
        if _sys.platform == "win32":
            resolved = shutil.which(command)
            if resolved:
                command = resolved

        Example: connect("npx", ["-y", "@modelcontextprotocol/server-postgres", "..."])
        """'''

    fixed = '''    def connect(self, command: str, args: List[str] = None, env: Dict[str, str] = None):
        """
        Registers an MCP server via stdio.
        Example: connect("npx", ["-y", "@modelcontextprotocol/server-postgres", "..."])
        """
        import shutil
        import sys as _sys
        if _sys.platform == "win32":
            resolved = shutil.which(command)
            if resolved:
                command = resolved'''

    content = content.replace(broken, fixed)
    
    with open(path, 'w', encoding='utf-8') as f:
        f.write(content)

fix_file(r'd:\Aeve\thinking\mcp_client.py')
fix_file(r'd:\Aeve\thinking\mcp_client_patched.py')
print('Fixed broken docstring')
