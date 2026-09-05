# ──────────────────────────────────────────────────────────────────
# aeve_lsp/servers.py — Language → LSP server command registry
# ──────────────────────────────────────────────────────────────────
"""
Each entry maps a language key to the command needed to start its
LSP server over stdio, plus a quick check command to verify the
binary exists.  Adding a new language = adding one dict entry.

Only languages with a known, widely-installed LSP server are listed.
All other languages (50+ via tree-sitter) pass straight through to
Aeve's existing CLI-based verify pipeline.
"""

import shutil
from typing import Optional

# Map of file extensions to language keys used in this module
EXT_TO_LANG: dict[str, str] = {
    ".py":    "python",
    ".pyi":   "python",
    ".ts":    "typescript",
    ".tsx":   "typescript",
    ".js":    "javascript",
    ".jsx":   "javascript",
    ".go":    "go",
    ".rs":    "rust",
    ".c":     "c_cpp",
    ".cpp":   "c_cpp",
    ".cc":    "c_cpp",
    ".cxx":   "c_cpp",
    ".h":     "c_cpp",
    ".hpp":   "c_cpp",
    ".java":  "java",
    ".cs":    "csharp",
    ".php":   "php",
    ".rb":    "ruby",
    ".sh":    "bash",
    ".bash":  "bash",
    ".html":  "html",
    ".css":   "css",
    ".scss":  "css",
    ".json":  "json",
    ".yaml":  "yaml",
    ".yml":   "yaml",
    ".md":    "markdown",
    ".lua":   "lua",
    ".vue":   "vue",
    ".sql":   "sql",
    ".dockerfile": "dockerfile",
}

# LSP language IDs expected by the servers (for didOpen)
LANG_IDS: dict[str, str] = {
    "python":     "python",
    "typescript": "typescript",
    "javascript": "javascript",
    "go":         "go",
    "rust":       "rust",
    "c_cpp":      "cpp",
    "java":       "java",
    "csharp":     "csharp",
    "php":        "php",
    "ruby":       "ruby",
    "bash":       "shellscript",
    "html":       "html",
    "css":        "css",
    "json":       "json",
    "yaml":       "yaml",
    "markdown":   "markdown",
    "lua":        "lua",
    "vue":        "vue",
    "sql":        "sql",
    "dockerfile": "dockerfile",
}

# Server definitions. Only the "cmd" field is required.
# "check" is the binary whose existence we verify before spawning.
SERVERS: dict[str, dict] = {
    "python": {
        "cmd":      ["pyright-langserver", "--stdio"],
        "check":    "pyright-langserver",
        "settings": {"python": {"analysis": {"typeCheckingMode": "basic"}}},
    },
    "typescript": {
        "cmd":      ["typescript-language-server", "--stdio"],
        "check":    "typescript-language-server",
        "settings": {},
    },
    "javascript": {
        "cmd":      ["typescript-language-server", "--stdio"],
        "check":    "typescript-language-server",
        "settings": {},
    },
    "go": {
        "cmd":      ["gopls", "serve"],
        "check":    "gopls",
        "settings": {},
    },
    "rust": {
        "cmd":      ["rust-analyzer"],
        "check":    "rust-analyzer",
        "settings": {},
    },
    "c_cpp": {
        "cmd":      ["clangd", "--background-index"],
        "check":    "clangd",
        "settings": {},
    },
    "java": {
        "cmd":      ["jdtls"],
        "check":    "jdtls",
        "settings": {},
    },
    "csharp": {
        "cmd":      ["csharp-ls"],
        "check":    "csharp-ls",
        "settings": {},
    },
    "php": {
        "cmd":      ["intelephense", "--stdio"],
        "check":    "intelephense",
        "settings": {},
    },
    "ruby": {
        "cmd":      ["solargraph", "stdio"],
        "check":    "solargraph",
        "settings": {},
    },
    "bash": {
        "cmd":      ["bash-language-server", "start"],
        "check":    "bash-language-server",
        "settings": {},
    },
    "html": {
        "cmd":      ["vscode-html-language-server", "--stdio"],
        "check":    "vscode-html-language-server",
        "settings": {},
    },
    "css": {
        "cmd":      ["vscode-css-language-server", "--stdio"],
        "check":    "vscode-css-language-server",
        "settings": {},
    },
    "json": {
        "cmd":      ["vscode-json-language-server", "--stdio"],
        "check":    "vscode-json-language-server",
        "settings": {},
    },
    "yaml": {
        "cmd":      ["yaml-language-server", "--stdio"],
        "check":    "yaml-language-server",
        "settings": {},
    },
    "markdown": {
        "cmd":      ["marksman", "server"],
        "check":    "marksman",
        "settings": {},
    },
    "lua": {
        "cmd":      ["lua-language-server"],
        "check":    "lua-language-server",
        "settings": {},
    },
    "vue": {
        "cmd":      ["vls"],
        "check":    "vls",
        "settings": {},
    },
    "sql": {
        "cmd":      ["sqls"],
        "check":    "sqls",
        "settings": {},
    },
    "dockerfile": {
        "cmd":      ["docker-langserver", "--stdio"],
        "check":    "docker-langserver",
        "settings": {},
    },
}


def lang_for_ext(ext: str) -> Optional[str]:
    """Return the language key for a file extension, or None."""
    return EXT_TO_LANG.get(ext.lower())


def lang_id(lang: str) -> str:
    """Return the LSP languageId string for a language key."""
    return LANG_IDS.get(lang, lang)


def server_available(lang: str) -> bool:
    """Check if the LSP server binary is installed on this machine."""
    spec = SERVERS.get(lang)
    if not spec:
        return False
    return shutil.which(spec["check"]) is not None


def server_cmd(lang: str) -> Optional[list[str]]:
    """Return the command to start the LSP server, or None."""
    spec = SERVERS.get(lang)
    return spec["cmd"] if spec else None


def server_settings(lang: str) -> dict:
    """Return initialization settings for the server."""
    spec = SERVERS.get(lang)
    return spec.get("settings", {}) if spec else {}
