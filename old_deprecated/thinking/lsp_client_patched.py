import os
import subprocess
import json
from memory.logger import get_logger

logger = get_logger(__name__)

def find_nearest_tsconfig(start_dir: str) -> str:
    current = os.path.abspath(start_dir)
    while True:
        cfg = os.path.join(current, "tsconfig.json")
        if os.path.exists(cfg):
            return cfg
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return None

def check_syntax(file_path: str, lang: str = "python") -> str:
    """
    Simulates a 1-second LSP check by running a fast local type/syntax checker.
    For Python, runs `pyright <file> --outputjson`.
    For TypeScript, discovers `tsconfig.json` or runs `tsc --noEmit <file>` with smart filters.
    """
    if not os.path.exists(file_path):
        return f"Error: File {file_path} does not exist."
            break
        current = parent
    return None

def check_syntax(file_path: str, lang: str = "python") -> str:
    """
    Simulates a 1-second LSP check by running a fast local type/syntax checker.
    For Python, runs `pyright <file> --outputjson`.
    For TypeScript, discovers `tsconfig.json` or runs `tsc --noEmit <file>` with smart filters.
    """
    if not os.path.exists(file_path):
        return f"Error: File {file_path} does not exist."

    if lang == "python":
        # Check if pyright is installed
        try:
            result = subprocess.run(
                ["pyright", file_path, "--outputjson"],
                capture_output=True,
                text=True,
                check=False
            )
            
            # If pyright is not found, fallback to basic python syntax check
            if result.returncode == 127 or "not found" in result.stderr.lower():
                raise FileNotFoundError()
                
            try:
                data = json.loads(result.stdout)
                errors = data.get("generalDiagnostics", [])
                if not errors:
                    return "No syntax or type errors found! (Clean compilation)"
                
                output = [f"Found {len(errors)} issues:"]
                for err in errors:
                    msg = err.get("message", "")
                    sev = err.get("severity", "error")
                    range_info = err.get("range", {}).get("start", {})
                return "No basic syntax errors found! (Note: pyright is missing, so strict type checking was bypassed)"
            return f"Syntax Error:\n{result.stderr}"

    elif lang in ["typescript", "ts", "tsx", "javascript", "js", "jsx"]:
        try:
            target_dir = os.path.dirname(os.path.abspath(file_path))
            tsconfig_path = find_nearest_tsconfig(target_dir)
            
            if tsconfig_path:
                cmd = ["tsc", "--noEmit", "--project", tsconfig_path]
            else:
                cmd = ["tsc", "--noEmit", "--skipLibCheck", "--target", "ESNext", "--moduleResolution", "node", "--jsx", "preserve", file_path]
                
            result = subprocess.run(cmd, capture_output=True, text=True, check=False)
            
            if result.returncode == 0:
                return "No syntax or type errors found! (Clean compilation)"
                
            import re
            filtered_lines = []
            ignore_patterns = [
                r"Cannot find name '(window|document|console|setTimeout|clearTimeout|setInterval|clearInterval|global|process|fetch)'",
                r"Cannot find module",
                r"implicitly has an 'any' type",
                r"Cannot find global type",
                r"Cannot use JSX unless the '--jsx' flag is provided",
                r"File '.*' is not under 'rootDir'"
            ]
            
            for line in result.stdout.split('\n'):
                if not line.strip(): continue
                if any(re.search(pat, line) for pat in ignore_patterns):
                    continue
                filtered_lines.append(line)
                
            if not filtered_lines:
                return "No blocking syntax errors found! (Cleaned via smart filter)"
                
            return f"TypeScript/JavaScript Errors:\n" + "\n".join(filtered_lines)[:2000]
            
        except (FileNotFoundError, OSError):
            return "Error: `tsc` command not found. Please install typescript globally."

    # Anything the two branches above don't handle (C, C++, Go, Rust, Java,
    # shell, Ruby, PHP, JSON/TOML/YAML, ...) is delegated to thinking.verify,
    # which already syntax-checks those by file extension with the right tool
    # (g++ -fsyntax-only, gofmt -e, cargo/rustc, javac, bash -n, ...). These two
    # code paths used to diverge ΓÇö that is exactly why a C++ file reported
    # "language not supported" HERE while the verify phase compiled it fine.
    # Lazy import keeps lsp_client free of any import cycle via executor.
    try:
        from thinking import verify
        res = verify.check_file(file_path)
        if res.status == verify.OK:
            return f"No syntax errors found! (clean compile via {res.checker or 'syntax check'})"
        if res.status == verify.BROKEN:
            detail = (res.detail or "(no compiler output)").strip()
            return f"Syntax/compile errors ({res.checker}):\n{detail[:2000]}"
        # UNKNOWN ΓÇö no checker for this extension, or the toolchain is missing.
        reason = res.detail or "no syntax checker available for this file type"
        return (f"Could not syntax-check {os.path.basename(file_path)} "
                f"(lang '{lang}'): {reason}.")
    except Exception as e:
        logger.warning(f"delegated syntax check for {file_path} failed: {e}")
        return f"Error: could not syntax-check '{lang}' file: {e}"
            return f"Syntax Error:\n{result.stderr}"

    elif lang in ["typescript", "ts", "tsx", "javascript", "js", "jsx"]:
        try:
            target_dir = os.path.dirname(os.path.abspath(file_path))
            tsconfig_path = find_nearest_tsconfig(target_dir)
            
            if tsconfig_path:
                cmd = ["tsc", "--noEmit", "--project", tsconfig_path]
            else:
                cmd = ["tsc", "--noEmit", "--skipLibCheck", "--target", "ESNext", "--moduleResolution", "node", "--jsx", "preserve", file_path]
                
            result = subprocess.run(cmd, capture_output=True, text=True, check=False)
            
            if result.returncode == 0:
                return "No syntax or type errors found! (Clean compilation)"
                
            import re
            filtered_lines = []
            ignore_patterns = [
                r"Cannot find name '(window|document|console|setTimeout|clearTimeout|setInterval|clearInterval|global|process|fetch)'",
                r"Cannot find module",
                r"implicitly has an 'any' type",
                r"Cannot find global type",
                r"Cannot use JSX unless the '--jsx' flag is provided",
                r"File '.*' is not under 'rootDir'"
            ]
            
            for line in result.stdout.split('\n'):
                if not line.strip(): continue
                if any(re.search(pat, line) for pat in ignore_patterns):
                    continue
                filtered_lines.append(line)
                
            if not filtered_lines:
                return "No blocking syntax errors found! (Cleaned via smart filter)"
                
            return f"TypeScript/JavaScript Errors:\n" + "\n".join(filtered_lines)[:2000]
            
        except (FileNotFoundError, OSError):
            return "Error: `tsc` command not found. Please install typescript globally."

    # Anything the two branches above don't handle (C, C++, Go, Rust, Java,
    # shell, Ruby, PHP, JSON/TOML/YAML, ...) is delegated to thinking.verify,
    # which already syntax-checks those by file extension with the right tool
    # (g++ -fsyntax-only, gofmt -e, cargo/rustc, javac, bash -n, ...). These two
    # code paths used to diverge — that is exactly why a C++ file reported
    # "language not supported" HERE while the verify phase compiled it fine.
    # Lazy import keeps lsp_client free of any import cycle via executor.
    try:
        from thinking import verify
        res = verify.check_file(file_path)
        if res.status == verify.OK:
            return f"No syntax errors found! (clean compile via {res.checker or 'syntax check'})"
        if res.status == verify.BROKEN:
            detail = (res.detail or "(no compiler output)").strip()
            return f"Syntax/compile errors ({res.checker}):\n{detail[:2000]}"
        # UNKNOWN — no checker for this extension, or the toolchain is missing.
        reason = res.detail or "no syntax checker available for this file type"
        return (f"Could not syntax-check {os.path.basename(file_path)} "
                f"(lang '{lang}'): {reason}.")
    except Exception as e:
        logger.warning(f"delegated syntax check for {file_path} failed: {e}")
        return f"Error: could not syntax-check '{lang}' file: {e}"
