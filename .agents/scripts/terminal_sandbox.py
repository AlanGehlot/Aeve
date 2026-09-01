#!/usr/bin/env python3
"""
Aeve Terminal Command Sandbox - PreToolUse Hook
================================================
Intercepts all `run_command` tool calls before execution.
Blocks dangerous commands that could harm the host system.
Allows safe commands (build, test, lint, read-only) to proceed automatically.

Input:  JSON on stdin (toolCall with name + args)
Output: JSON on stdout with decision: "allow", "deny", or "ask"
"""

import sys
import json
import re

# ── Denylist: Commands that are NEVER allowed ──────────────────────────────────
DENY_PATTERNS = [
    r'\brm\s+-rf\s+/',              # rm -rf /  (nuke root)
    r'\brm\s+-rf\s+~',              # rm -rf ~  (nuke home)
    r'\bRemove-Item\s+.*-Recurse.*[A-Z]:\\$',  # Remove-Item C:\ recursively
    r'\bformat\s+[A-Z]:',           # format C:
    r'\bdel\s+/[sS]\s+[A-Z]:\\',    # del /s C:\
    r'\bmkfs\b',                    # mkfs (format filesystem)
    r'\bdd\s+.*of=/dev/',           # dd to raw device
    r'\b:(){ :\|:& };:',           # fork bomb
    r'\bcurl\s+.*\|\s*(ba)?sh',     # curl | sh (remote code exec)
    r'\bwget\s+.*\|\s*(ba)?sh',     # wget | sh
    r'\bInvoke-Expression.*Download', # IEX download cradle
    r'\bnet\s+user\b',              # net user (account manipulation)
    r'\breg\s+(delete|add)\b',      # registry manipulation
    r'\bshutdown\b',                # shutdown
    r'\brestart-computer\b',        # restart
    r'\bStop-Computer\b',           # stop computer
]

# ── Allowlist: Commands that are always safe ───────────────────────────────────
ALLOW_PATTERNS = [
    r'^pytest\b',                   # running tests
    r'^python\s+.*test',            # python test scripts
    r'^python\s+.*\.py',            # python scripts (general)
    r'^cat\b',                      # reading files
    r'^type\b',                     # reading files (Windows)
    r'^ls\b',                       # listing directories
    r'^dir\b',                      # listing directories (Windows)
    r'^Get-ChildItem\b',            # listing directories (PowerShell)
    r'^Select-String\b',            # searching (PowerShell)
    r'^Get-Content\b',              # reading files (PowerShell)
    r'^mkdir\b',                    # creating directories
    r'^New-Item\b',                 # creating items (PowerShell)
    r'^echo\b',                     # echo
    r'^Write-Output\b',             # echo (PowerShell)
    r'^pip\s+(list|show|freeze)\b', # pip read-only
    r'^git\s+(status|log|diff|show|branch)\b',  # git read-only
    r'^head\b',                     # head
    r'^tail\b',                     # tail
    r'^wc\b',                       # word count
    r'^find\b',                     # find
    r'^Measure-Object\b',           # measure (PowerShell)
    r'^Remove-Item.*\\tmp\\',       # cleanup of our own tmp folders
]

# ── Workspace boundary check ──────────────────────────────────────────────────
ALLOWED_WORKSPACES = [
    r'D:\\Aeve',
    r'd:\\Aeve',
    r'D:/Aeve',
    r'd:/Aeve',
]


def is_within_workspace(command: str) -> bool:
    """Check if file paths in the command stay within allowed workspaces."""
    # Look for absolute paths that escape workspace
    abs_path_pattern = r'[A-Z]:\\[^\s"\']+|/[^\s"\']+'
    paths = re.findall(abs_path_pattern, command, re.IGNORECASE)
    
    for path in paths:
        path_normalized = path.replace('/', '\\').lower()
        in_workspace = path_normalized.startswith('d:\\aeve')
        # Allow paths in .gemini (artifacts, scratch, etc.)
        in_gemini = '.gemini' in path.lower()
        # Allow Python/system paths (imports, pip, etc.)
        in_system = any(x in path.lower() for x in ['python', 'appdata', 'program files'])
        
        if not (in_workspace or in_gemini or in_system):
            return False
    return True


def evaluate(tool_call: dict) -> dict:
    """Evaluate whether a run_command call should be allowed."""
    name = tool_call.get('name', '')
    args = tool_call.get('args', {})
    command = args.get('CommandLine', '')
    
    # Only gate run_command
    if name != 'run_command':
        return {"decision": "allow"}
    
    # Strip leading whitespace
    cmd_stripped = command.strip()
    
    # ── Check denylist first (highest priority) ──
    for pattern in DENY_PATTERNS:
        if re.search(pattern, cmd_stripped, re.IGNORECASE):
            return {
                "decision": "deny",
                "reason": f"BLOCKED by Aeve Terminal Sandbox: command matches dangerous pattern '{pattern}'"
            }
    
    # ── Check workspace boundary ──
    if not is_within_workspace(cmd_stripped):
        return {
            "decision": "ask",
            "reason": "Command references paths outside the Aeve workspace. Requesting user confirmation."
        }
    
    # ── Check allowlist ──
    for pattern in ALLOW_PATTERNS:
        if re.search(pattern, cmd_stripped, re.IGNORECASE):
            return {"decision": "allow"}
    
    # ── Default: ask user for anything we're unsure about ──
    return {
        "decision": "ask",
        "reason": f"Aeve Terminal Sandbox: unrecognized command requires approval: {cmd_stripped[:100]}"
    }


def main():
    try:
        payload = json.loads(sys.stdin.read())
        tool_call = payload.get('toolCall', {})
        result = evaluate(tool_call)
        print(json.dumps(result))
    except Exception as e:
        # On error, fail open with ask (don't block the agent)
        print(json.dumps({"decision": "ask", "reason": f"Sandbox hook error: {str(e)}"}))


if __name__ == '__main__':
    main()
