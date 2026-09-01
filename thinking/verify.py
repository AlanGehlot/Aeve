"""
Compile / syntax verification for edited files.

Why this exists: `check_syntax` (thinking/lsp_client.py) understands Python and
TypeScript and nothing else, and it only runs when the model chooses to call it.
So a run that wrote 14KB of C++ never compiled it — the tetris and mario runs
both wrote a file, declared success, and only discovered a missing toolchain
afterwards, if at all.

Two things are separate on purpose:

  * `check_file` — "does this one file parse/compile", per language, cheap.
  * `verify_files` — run that over everything an execution phase touched.

The design constraints that matter:

* **Syntax-only wherever possible.** `g++ -fsyntax-only` and `bash -n` answer
  "is this well-formed" without linking, so a missing library is not reported as
  a broken edit. Verification that fails for reasons the agent cannot fix is
  worse than no verification — it would block completion forever.
* **A missing toolchain is not a failure.** No `g++` means "unknown", never
  "broken". Reporting a machine's missing compiler as the model's bug would send
  the agent off editing correct code.
* **Hard timeout.** A compiler that hangs must not hang the run.
* **Never raises.** This is a safety net; a safety net that can throw is a trap.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence

from memory.logger import get_logger

logger = get_logger(__name__)

TIMEOUT = 45          #: seconds per file; a compiler slower than this is broken
MAX_DETAIL = 1200     #: chars of compiler output kept per file

OK, BROKEN, UNKNOWN = "ok", "broken", "unknown"


@dataclass
class CheckResult:
    path: str
    status: str          # OK / BROKEN / UNKNOWN
    detail: str = ""
    checker: str = ""

    @property
    def failed(self) -> bool:
        return self.status == BROKEN


def _run(cmd: Sequence[str], cwd: Optional[str] = None):
    """Run a checker. Returns (returncode, combined output) or None if absent."""
    exe = shutil.which(cmd[0])
    if not exe:
        return None
    try:
        p = subprocess.run(list(cmd), capture_output=True, text=True,
                           timeout=TIMEOUT, cwd=cwd,
                           encoding="utf-8", errors="replace")
        return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()
    except subprocess.TimeoutExpired:
        return 1, f"{cmd[0]}: timed out after {TIMEOUT}s"
    except OSError as e:
        return None if isinstance(e, FileNotFoundError) else (1, str(e))


def _nearest(start: str, filename: str) -> Optional[str]:
    """Walk up looking for a project marker (tsconfig.json, Cargo.toml, ...)."""
    cur = os.path.dirname(os.path.abspath(start))
    while True:
        candidate = os.path.join(cur, filename)
        if os.path.exists(candidate):
            return candidate
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


# --------------------------------------------------------------------------- #
# Per-language checkers. Each returns a CheckResult or None ("not my language").
# --------------------------------------------------------------------------- #

def _check_python(path: str) -> CheckResult:
    # py_compile only: it is stdlib, instant, and answers exactly the question.
    # A type checker answers a different, noisier question and would report
    # pre-existing issues in untouched code as if this edit caused them.
    r = _run(["python", "-m", "py_compile", path]) or _run(["python3", "-m", "py_compile", path])
    if r is None:
        return CheckResult(path, UNKNOWN, "no python interpreter on PATH", "py_compile")
    code, out = r
    return CheckResult(path, OK if code == 0 else BROKEN, out, "py_compile")


def _check_node(path: str) -> CheckResult:
    r = _run(["node", "--check", path])
    if r is None:
        return CheckResult(path, UNKNOWN, "node not installed", "node --check")
    code, out = r
    return CheckResult(path, OK if code == 0 else BROKEN, out, "node --check")


def _check_ts(path: str) -> CheckResult:
    cfg = _nearest(path, "tsconfig.json")
    cmd = (["tsc", "--noEmit", "--project", cfg] if cfg else
           ["tsc", "--noEmit", "--skipLibCheck", "--target", "ESNext",
            "--moduleResolution", "node", "--jsx", "preserve", path])
    r = _run(cmd)
    if r is None:
        # tsc missing is common and not the agent's problem; node can still
        # answer the syntax question for plain JS-ish files.
        return CheckResult(path, UNKNOWN, "tsc not installed", "tsc")
    code, out = r
    return CheckResult(path, OK if code == 0 else BROKEN, out, "tsc --noEmit")


def _check_cfamily(path: str) -> CheckResult:
    cpp = os.path.splitext(path)[1].lower() not in (".c",)
    for exe, std in ((("g++" if cpp else "gcc"), "c++17"),
                     (("clang++" if cpp else "clang"), "c++17")):
        # -fsyntax-only parses and type-checks without linking, so a missing
        # library (SFML, SDL) is NOT reported as a broken file. Missing HEADERS
        # still are, which is correct: the code genuinely cannot build.
        cmd = [exe, "-fsyntax-only"] + ([f"-std={std}"] if cpp else []) + [path]
        r = _run(cmd)
        if r is None:
            continue
        code, out = r
        return CheckResult(path, OK if code == 0 else BROKEN, out, f"{exe} -fsyntax-only")
    return CheckResult(path, UNKNOWN, "no C/C++ compiler on PATH", "gcc/clang")


def _check_go(path: str) -> CheckResult:
    # gofmt -e reports syntax errors without needing a module or dependencies.
    r = _run(["gofmt", "-e", path])
    if r is None:
        return CheckResult(path, UNKNOWN, "gofmt not installed", "gofmt -e")
    code, out = r
    return CheckResult(path, OK if code == 0 else BROKEN, out, "gofmt -e")


def _check_rust(path: str) -> CheckResult:
    cargo = _nearest(path, "Cargo.toml")
    if cargo:
        r = _run(["cargo", "check", "--quiet"], cwd=os.path.dirname(cargo))
        if r is not None:
            code, out = r
            return CheckResult(path, OK if code == 0 else BROKEN, out, "cargo check")
    with tempfile.TemporaryDirectory() as tmp:
        r = _run(["rustc", "--edition", "2021", "--emit=metadata",
                  "--crate-type", "lib", "-o", os.path.join(tmp, "out"), path])
    if r is None:
        return CheckResult(path, UNKNOWN, "no rust toolchain on PATH", "rustc")
    code, out = r
    return CheckResult(path, OK if code == 0 else BROKEN, out, "rustc --emit=metadata")


def _check_java(path: str) -> CheckResult:
    with tempfile.TemporaryDirectory() as tmp:
        r = _run(["javac", "-d", tmp, path])
    if r is None:
        return CheckResult(path, UNKNOWN, "javac not installed", "javac")
    code, out = r
    return CheckResult(path, OK if code == 0 else BROKEN, out, "javac")


def _check_shell(path: str) -> CheckResult:
    r = _run(["bash", "-n", path])
    if r is None:
        return CheckResult(path, UNKNOWN, "bash not installed", "bash -n")
    code, out = r
    return CheckResult(path, OK if code == 0 else BROKEN, out, "bash -n")


def _check_ruby(path: str) -> CheckResult:
    r = _run(["ruby", "-c", path])
    if r is None:
        return CheckResult(path, UNKNOWN, "ruby not installed", "ruby -c")
    code, out = r
    return CheckResult(path, OK if code == 0 else BROKEN, out, "ruby -c")


def _check_php(path: str) -> CheckResult:
    r = _run(["php", "-l", path])
    if r is None:
        return CheckResult(path, UNKNOWN, "php not installed", "php -l")
    code, out = r
    return CheckResult(path, OK if code == 0 else BROKEN, out, "php -l")


def _check_data(path: str) -> CheckResult:
    """JSON / TOML / YAML parse in-process — no external tool needed."""
    ext = os.path.splitext(path)[1].lower()
    try:
        raw = open(path, "r", encoding="utf-8", errors="replace").read()
    except OSError as e:
        return CheckResult(path, UNKNOWN, str(e), "read")
    try:
        if ext == ".json":
            json.loads(raw)
            return CheckResult(path, OK, "", "json.loads")
        if ext == ".toml":
            try:
                import tomllib
            except ImportError:
                return CheckResult(path, UNKNOWN, "tomllib unavailable", "toml")
            tomllib.loads(raw)
            return CheckResult(path, OK, "", "tomllib")
        if ext in (".yaml", ".yml"):
            try:
                import yaml
            except ImportError:
                return CheckResult(path, UNKNOWN, "pyyaml not installed", "yaml")
            yaml.safe_load(raw)
            return CheckResult(path, OK, "", "yaml.safe_load")
    except Exception as e:
        return CheckResult(path, BROKEN, f"{type(e).__name__}: {e}", ext.lstrip("."))
    return CheckResult(path, UNKNOWN, "", "")


_BY_EXT = {
    ".py": _check_python, ".pyi": _check_python,
    ".js": _check_node, ".mjs": _check_node, ".cjs": _check_node,
    ".jsx": _check_ts, ".ts": _check_ts, ".tsx": _check_ts,
    ".c": _check_cfamily, ".h": _check_cfamily,
    ".cpp": _check_cfamily, ".cc": _check_cfamily, ".cxx": _check_cfamily,
    ".hpp": _check_cfamily, ".hh": _check_cfamily,
    ".go": _check_go, ".rs": _check_rust, ".java": _check_java,
    ".sh": _check_shell, ".bash": _check_shell,
    ".rb": _check_ruby, ".php": _check_php,
    ".json": _check_data, ".toml": _check_data,
    ".yaml": _check_data, ".yml": _check_data,
}

SUPPORTED_EXTENSIONS = sorted(_BY_EXT)


def check_file(path: str) -> CheckResult:
    """Verify one file. Never raises."""
    try:
        if not os.path.isfile(path):
            return CheckResult(path, UNKNOWN, "file does not exist", "")
        fn = _BY_EXT.get(os.path.splitext(path)[1].lower())
        if fn is None:
            return CheckResult(path, UNKNOWN, "no checker for this file type", "")
        res = fn(path)
        if res.detail:
            res.detail = res.detail[:MAX_DETAIL]
        return res
    except Exception as e:                      # a safety net must not throw
        logger.warning(f"Verification of {path} errored: {e}")
        return CheckResult(path, UNKNOWN, f"checker error: {e}", "")


def _run_test_suite(workspace_root: str) -> Optional[CheckResult]:
    """Auto-detects and runs the project's test suite, returning results if any."""
    import subprocess
    import os
    
    # Node.js (check package.json for test script)
    pkg_json = os.path.join(workspace_root, "package.json")
    if os.path.exists(pkg_json):
        try:
            with open(pkg_json, "r", encoding="utf-8") as f:
                if '"test"' in f.read():
                    r = _run(["npm", "test"], cwd=workspace_root)
                    if r is not None:
                        code, out = r
                        # Many npm projects don't have tests configured properly, ignore "no test specified"
                        if "no test specified" not in out:
                            return CheckResult("Test Suite", OK if code == 0 else BROKEN, out, "npm test")
        except Exception:
            pass
            
    # Python (check for pytest)
    if os.path.exists(os.path.join(workspace_root, "pytest.ini")) or os.path.exists(os.path.join(workspace_root, "tests")):
        r = _run(["pytest"], cwd=workspace_root)
        if r is not None:
            code, out = r
            if "no tests ran" not in out:
                return CheckResult("Test Suite", OK if code == 0 else BROKEN, out, "pytest")
                
    # Rust (cargo test)
    if os.path.exists(os.path.join(workspace_root, "Cargo.toml")):
        r = _run(["cargo", "test", "--quiet"], cwd=workspace_root)
        if r is not None:
            code, out = r
            return CheckResult("Test Suite", OK if code == 0 else BROKEN, out, "cargo test")
            
    return None

def verify_files(paths: Sequence[str], workspace_root: Optional[str] = None) -> List[CheckResult]:
    seen, out = set(), []
    for p in paths:
        real = os.path.abspath(p)
        if real in seen:
            continue
        seen.add(real)
        out.append(check_file(real))
        
    # Auto-run tests if requested and available
    if workspace_root:
        test_res = _run_test_suite(workspace_root)
        if test_res:
            out.append(test_res)
            
    return out


def format_report(results: Sequence[CheckResult]) -> str:
    """The message handed back to the model. Empty when nothing is broken."""
    broken = [r for r in results if r.failed]
    if not broken:
        return ""
    lines = [f"Verification failed for {len(broken)} file(s) you edited. "
             f"Fix these before finishing:"]
    for r in broken:
        lines.append(f"\n--- {os.path.basename(r.path)}  ({r.checker}) ---")
        lines.append(r.detail or "(no output)")
    return "\n".join(lines)


def summarise(results: Sequence[CheckResult]) -> str:
    """One line for the log / UI."""
    ok = sum(r.status == OK for r in results)
    bad = sum(r.status == BROKEN for r in results)
    unknown = sum(r.status == UNKNOWN for r in results)
    bits = [f"{ok} ok"]
    if bad:
        bits.append(f"{bad} broken")
    if unknown:
        bits.append(f"{unknown} unchecked")
    return ", ".join(bits)


# --------------------------------------------------------------------------- #
# Orchestration — the entry point core._execute_with_verification imports.
#
# `run_verification` syntax-checks the files an execution phase touched, and —
# only when the `verify` setting is an explicit command (not auto/off) — runs
# that command too. The result is wrapped in a report whose interface
# (ok / ran / unchecked / summary() / feedback()) is exactly what the verify
# loop in core.py consumes.
#
# Syntax-only for "auto" is deliberate and matches this module's contract:
# verification that fails for reasons the agent cannot fix (an unrelated failing
# test, a missing library) is worse than none. Opt into a full command by
# setting `behaviour.verify` to it (e.g. "pytest -q", "npm test").
# --------------------------------------------------------------------------- #

_AUTO_SETTINGS = {"", "auto", "on", "true", "1", "yes", "default"}


@dataclass
class VerificationReport:
    results: List[CheckResult]
    command: Optional[str] = None
    command_code: Optional[int] = None
    command_output: str = ""

    @property
    def unchecked(self) -> List[str]:
        return [r.path for r in self.results if r.status == UNKNOWN]

    @property
    def ran(self) -> bool:
        """True if anything was actually verified (a file checked, or a command
        run). All-UNKNOWN with no command means nothing ran."""
        checked = any(r.status in (OK, BROKEN) for r in self.results)
        return checked or self.command_code is not None

    @property
    def ok(self) -> bool:
        if any(r.failed for r in self.results):
            return False
        if self.command_code not in (None, 0):
            return False
        return self.ran

    def summary(self) -> str:
        s = summarise(self.results)
        if self.command_code is not None:
            head = (self.command or "command").split()[0]
            s += f"; {head} {'ok' if self.command_code == 0 else 'failed'}"
        return s

    def feedback(self) -> str:
        """Detailed failure text handed to the fix loop / final message."""
        parts = []
        fr = format_report(self.results)
        if fr:
            parts.append(fr)
        if self.command_code not in (None, 0):
            parts.append(f"Command `{self.command}` failed (exit "
                         f"{self.command_code}):\n"
                         f"{(self.command_output or '')[:MAX_DETAIL]}")
        return "\n\n".join(parts)


async def run_verification(workspace: Optional[str],
                           files: Sequence[str],
                           setting: str = "auto") -> VerificationReport:
    """Verify the files an execution phase touched. Never raises; blocking work
    (compilers, the verify command) runs off the event loop."""
    import asyncio
    import shlex

    loop = asyncio.get_running_loop()
    paths = [p for p in (files or []) if p]
    s = (setting or "auto").strip()
    # `verify: off` is the master switch for both the outer verification loop
    # and this lower-level helper.  Calling this helper directly used to still
    # compile files, making the documented opt-out depend on which call path
    # reached it.
    if s.lower() == "off":
        return VerificationReport([])
    try:
        results = await loop.run_in_executor(None, lambda: verify_files(paths))
    except Exception as e:                        # a safety net must not throw
        logger.warning(f"run_verification syntax pass failed: {e}")
        results = []

    command = None
    code: Optional[int] = None
    output = ""
    if s.lower() not in _AUTO_SETTINGS:
        # explicit `verify` command, e.g. "pytest -q" or "npm test"
        command = s
        try:
            argv = shlex.split(s)
        except ValueError:
            argv = s.split()
        try:
            r = await loop.run_in_executor(None, lambda: _run(argv, cwd=workspace))
        except Exception as e:
            r = (1, str(e))
        if r is not None:
            code, output = r
        else:                                     # tool missing -> not the bug
            logger.info(f"verify command '{s}' not runnable (tool absent); "
                        f"syntax checks only.")
            command = None
    return VerificationReport(results, command, code, output)
