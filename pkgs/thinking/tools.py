# tools.py
# Contains standard Claude-formatted JSON schemas for Aeve's tools.

GLOB_TOOL = {
    "name": "glob",
    "description": "Finds files matching a specific pattern (e.g., finding all test files). Use this to navigate the repository and find where code lives without opening every single file.",
    "input_schema": {
        "type": "object",
        "properties": {
            "cwd": {"type": "string",
                     "description": "Directory to run in, relative to the project root. Defaults to the project root."},
            "pattern": {
                "type": "string",
                "description": "The glob pattern, e.g., '**/*.test.ts'"
            }
        },
        "required": ["pattern"]
    }
}

RIPGREP_TOOL = {
    "name": "ripgrep",
    "description": "Searches for specific strings or regex patterns across the entire codebase. Extremely fast because it uses ripgrep locally.",
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {"type": "string",
                     "description": "Directory or file to search, relative to the project root. Defaults to the project root."},
            "pattern": {
                "type": "string",
                "description": "The regex or text to find."
            },
            "include": {
                "type": "string",
                "description": "Glob to restrict search. Leave blank if unknown."
            },
            "exclude": {
                "type": "string",
                "description": "Glob to ignore. Leave blank if unknown."
            }
        },
        "required": ["pattern"]
    }
}

LS_TOOL = {
    "name": "ls",
    "description": "Lists the contents of a specific directory to understand folder structures.",
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Directory path to list."
            }
        },
        "required": ["path"]
    }
}

READ_TOOL = {
    "name": "read",
    "description": "Reads the raw text content of a specified file. Pulls exact file contents into the model's context window once you know what you are looking for.",
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "The absolute or relative file path to read."
            },
            "offset": {
                "type": "integer",
                "description": "Starting line number to read from. Leave blank to read from the beginning."
            },
            "limit": {
                "type": "integer",
                "description": "Number of lines to read. Leave blank to read the whole file."
            }
        },
        "required": ["path"]
    }
}

NOTEBOOK_READ_TOOL = {
    "name": "notebook_read",
    "description": "Specifically designed to parse .ipynb (Jupyter Notebook) files cleanly, separating code cells from markdown and output.",
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "The path to the notebook file."
            }
        },
        "required": ["path"]
    }
}

BASH_TOOL = {
    "name": "bash",
    "description": "Executes a shell command in your terminal. Use this to run linters, compile code, or run test suites to verify logic.",
    "input_schema": {
        "type": "object",
        "properties": {
            "cwd": {"type": "string",
                     "description": "Directory to run in, relative to the project root. Defaults to the project root."},
            "timeout": {"type": "number",
                     "description": "Seconds before the command is killed (max 600, default 120)."},
            "command": {
                "type": "string",
                "description": "The bash/shell command to execute."
            }
        },
        "required": ["command"]
    }
}

AGENT_TOOL = {
    "name": "agent",
    "description": "Spawns a parallel 'sub-agent' with a fresh, clean context window. Used when you need to go down a deep rabbit hole without cluttering the main conversation thread.",
    "input_schema": {
        "type": "object",
        "properties": {
            "prompt": {
                "type": "string",
                "description": "Detailed instructions for the sub-agent."
            }
        },
        "required": ["prompt"]
    }
}

ASK_USER_TOOL = {
    "name": "ask_user",
    "description": "Pauses the agent's execution loop entirely to prompt the human developer in the terminal for clarification, approval, or business logic.",
    "input_schema": {
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "description": "The exact question shown to the user."
            }
        },
        "required": ["question"]
    }
}

CHECK_SYNTAX_TOOL = {
    "name": "check_syntax",
    "description": "Simulates an LSP to instantly check a file for syntax or type errors without running full tests. Supports python and ts.",
    "input_schema": {
        "type": "object",
        "properties": {
            "file_path": {
                "type": "string",
                "description": "Path to the file to check."
            },
            "lang": {
                "type": "string",
                "description": "Language of the file (python or ts). Default is python."
            }
        },
        "required": ["file_path"]
    }
}

PATCH_TOOL = {
    "name": "patch",
    "description": "Applies a SEARCH/REPLACE block to a file. It uses fuzzy matching, so it works even if line numbers drift or indentation changes slightly. Provide the exact code snippet to replace in 'search_block', and the new code in 'replace_block'.",
    "input_schema": {
        "type": "object",
        "properties": {
            "file_path": {
                "type": "string",
                "description": "Path to the file to modify."
            },
            "search_block": {
                "type": "string",
                "description": "The block of code to search for. Must be a contiguous block of lines currently in the file."
            },
            "replace_block": {
                "type": "string",
                "description": "The new block of code to replace the search block with."
            }
        },
        "required": ["file_path", "search_block", "replace_block"]
    }
}

FETCH_MEMORY_TOOL = {
    "name": "fetch_memory",
    "description": "Fetches the raw code content of a past interaction from the memory database using its Context Block ID. Use this if a memory summary seems relevant to your current task and you need to see the exact code that was written.",
    "input_schema": {
        "type": "object",
        "properties": {
            "entry_id": {
                "type": "integer",
                "description": "The integer ID of the Context Block to retrieve (e.g., 42)."
            }
        },
        "required": ["entry_id"]
    }
}

AEVE_READ_TOOL = {
    "name": "aeve_read",
    "description": "Reads a specific AST marker (function, class) from a file, pulling just the requested logic and its dependencies. If no marker is provided, it returns a structural outline (symbol map) of the file.",
    "input_schema": {
        "type": "object",
        "properties": {
            "file": {
                "type": "string",
                "description": "Path to the file to read."
            },
            "lang": {
                "type": "string",
                "description": "Language of the file (e.g., 'python', 'javascript'). Optional."
            },
            "marker": {
                "type": "string",
                "description": "The AST marker to read (e.g., 'my_function'). If omitted, this tool returns a structural outline (symbol map) of the entire file instead of the function body."
            }
        },
        "required": ["file"]
    }
}

AEVE_EDIT_TOOL = {
    "name": "aeve_edit",
    "description": "Safely applies an edit to specific line batches in a file.",
    "input_schema": {
        "type": "object",
        "properties": {
            "file": {
                "type": "string",
                "description": "Path to the file to edit."
            },
            "lang": {
                "type": "string",
                "description": "Language of the file (e.g., 'python')."
            },
            "batches": {
                "type": "array",
                "description": "A list of batch numbers where the target code is located (e.g., [1] or [3, 4]).",
                "items": {
                    "type": "integer"
                }
            },
            "search_block": {
                "type": "string",
                "description": "The exact original code block you want to replace."
            },
            "replace_block": {
                "type": "string",
                "description": "The new code block that will replace the search block."
            }
        },
        "required": ["file", "lang", "batches", "search_block", "replace_block"]
    }
}

# The complete static tool suite
STATIC_TOOLS = [
    GLOB_TOOL, RIPGREP_TOOL, LS_TOOL, 
    READ_TOOL, NOTEBOOK_READ_TOOL, 
    BASH_TOOL, AGENT_TOOL, ASK_USER_TOOL,
    CHECK_SYNTAX_TOOL, PATCH_TOOL, FETCH_MEMORY_TOOL,
    AEVE_READ_TOOL, AEVE_EDIT_TOOL
]

