"""
Shell execution.

What the previous implementation could not do, and now can:

* **Stream output.** A ten-minute build produced nothing at all until it
  finished. Output is now delivered incrementally through a callback, so the UI
  can show progress and the model can be handed partial output when something
  hangs.

* **Kill the whole process tree.** `process.kill()` kills only the direct child.
  `npm test`, `pytest -n`, `cargo build` and every other wrapper leave their
  real workers running - so a "timed out" build kept burning CPU, and the next
  run collided with it. POSIX now uses a process group, Windows uses
  `taskkill /T`.

* **Keep output when a command times out.** The old timeout path called
  `communicate()` a second time after `wait_for` had cancelled it, which is
  unreliable; the eventual fix threw the output away. Streaming means whatever
  was produced before the kill is already captured.

* **Run background processes.** Dev servers, watchers and `tail -f` could not
  be used at all: every command had to finish within the timeout. They can now
  be started, polled and stopped.

* **Decode correctly on Windows.** Console output there is usually cp1252 or
  an OEM codepage, not UTF-8. Decoding it as UTF-8 produces the mojibake
  already visible in this repo's own benchmark_task.txt.
"""
from __future__ import annotations

import asyncio
import locale
import os
import shutil
import signal
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional

from memory.logger import get_logger

logger = get_logger(__name__)

IS_WINDOWS = os.name == "nt"

OutputCallback = Optional[Callable[[str, str], Any]]   # (stream_name, text)


# --------------------------------------------------------------------------- #
# Platform details
# --------------------------------------------------------------------------- #

# --------------------------------------------------------------------------- #
# Shell discovery
#
# Nothing "runs Linux commands on Windows" - it runs them in a Linux
# environment. In preference order:
#
#   1. Git Bash / MSYS2  - already on most Windows dev machines (it ships with
#      Git), gives real bash plus the GNU coreutils the model expects, and uses
#      ordinary Windows paths. Cheapest possible answer.
#   2. WSL               - a genuine Linux kernel. Strongest compatibility, but
#      paths must be translated and crossing the filesystem boundary is slow.
#   3. PowerShell        - native, always present, but a different language.
#   4. cmd.exe           - last resort.
#
# The real fix is upstream of all of this: the built-in grep/glob/ls/read tools
# are Python and work everywhere, and project commands (pytest, npm test, cargo
# build) are already cross-platform. A POSIX shell is only needed when the model
# reaches for shell utilities, which the prompt now discourages.
# --------------------------------------------------------------------------- #

@dataclass
class ShellProfile:
    kind: str                 # bash | git-bash | msys2 | wsl | powershell | cmd
    argv: List[str]           # how to invoke it with a command string
    posix: bool               # POSIX utilities and syntax available?
    translate_paths: bool     # do host paths need converting?
    label: str = ""
    env: Dict[str, str] = field(default_factory=dict)   # extra process env (PATH, MSYSTEM)

    def describe(self) -> str:
        return f"{self.label or self.kind} ({'POSIX' if self.posix else 'non-POSIX'})"


def _git_bash() -> Optional[str]:
    """bash.exe from Git for Windows, which most Windows dev machines have."""
    found = shutil.which("bash")
    if found and "system32" not in found.lower():
        return found                       # not the WSL shim
    for root in (os.environ.get("ProgramFiles", r"C:\Program Files"),
                 os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                 os.environ.get("LOCALAPPDATA", "")):
        if not root:
            continue
        for rel in (r"Git\bin\bash.exe", r"Git\usr\bin\bash.exe",
                    r"Programs\Git\bin\bash.exe"):
            candidate = os.path.join(root, rel)
            if os.path.exists(candidate):
                return candidate
    return None


def _msys_root(bash_path: str) -> Optional[str]:
    """Install root of a Git-Bash/MSYS2 bash.exe — the dir that holds usr\\bin."""
    d = os.path.dirname(os.path.abspath(bash_path))
    for _ in range(3):
        if os.path.isdir(os.path.join(d, "usr", "bin")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return None


def _posix_env(bash_path: str) -> Dict[str, str]:
    """
    PATH (+ MSYSTEM) so a NON-login `bash -c` finds coreutils and the MinGW
    toolchain WITHOUT sourcing /etc/profile.

    Sourcing the profile is exactly what fires MSYS2's per-login post-install
    scripts (the `/etc/post-install/*.post: Permission denied` spam under Git
    Bash's Program-Files prefix) and pays a startup cost on every command. A
    real terminal only does that once; Aeve spawned a fresh login shell per
    command. Building PATH explicitly reproduces what the profile would set up,
    so we can drop the login shell entirely.
    """
    root = _msys_root(bash_path)
    env: Dict[str, str] = {"CHERE_INVOKING": "1"}
    if not root:
        env["MSYSTEM"] = "MINGW64"
        return env
    # Pick the toolchain prefix that actually exists. UCRT64 is MSYS2's current
    # default; mingw64 is Git Bash's / older MSYS2's; clang64 for the LLVM one.
    prefix, msystem = None, "MINGW64"
    for name, sysname in (("ucrt64", "UCRT64"), ("mingw64", "MINGW64"),
                          ("clang64", "CLANG64")):
        if os.path.isdir(os.path.join(root, name, "bin")):
            prefix, msystem = name, sysname
            break
    env["MSYSTEM"] = msystem
    dirs = ([os.path.join(root, prefix, "bin")] if prefix else []) + \
           [os.path.join(root, "usr", "local", "bin"),
            os.path.join(root, "usr", "bin"), os.path.join(root, "bin")]
    dirs = [p for p in dirs if os.path.isdir(p)]
    if dirs:
        env["PATH"] = os.pathsep.join(dirs + [os.environ.get("PATH", "")])
    return env


def _full_msys2() -> Optional[str]:
    """
    A full MSYS2 (one that ships `pacman`), preferred over Git Bash: its pacman
    can actually install dev libraries (SFML, SDL2, …) and its prefix is
    user-writable, so nothing to `rm` fails. Git Bash is a minimal MSYS2 for git
    with no package manager — which is why `pacman -S ...sfml` never worked.
    """
    roots: List[str] = []
    pac = shutil.which("pacman")
    if pac and "system32" not in pac.lower():
        r = _msys_root(pac)
        if r:
            roots.append(r)
    for var in ("MSYS2_ROOT", "MSYS64"):
        v = os.environ.get(var)
        if v:
            roots.append(v)
    roots += [r"C:\msys64", r"C:\msys2", r"C:\tools\msys64"]
    for root in roots:
        bash = os.path.join(root, "usr", "bin", "bash.exe")
        pacman = os.path.join(root, "usr", "bin", "pacman.exe")
        if os.path.exists(bash) and os.path.exists(pacman):
            return bash
    return None


def _wsl_available() -> bool:
    exe = shutil.which("wsl")
    if not exe:
        return False
    try:
        r = subprocess.run([exe, "-e", "true"], capture_output=True, timeout=8)
        return r.returncode == 0
    except Exception:
        return False


def to_wsl_path(path: str) -> str:
    """C:\\Aeve\\src -> /mnt/c/Aeve/src"""
    if not path:
        return path
    p = path.replace("\\", "/")
    if len(p) > 1 and p[1] == ":":
        return f"/mnt/{p[0].lower()}{p[2:]}"
    return p


def detect_shell(prefer_posix: bool = True) -> ShellProfile:
    if not IS_WINDOWS:
        for exe in ("bash", "sh"):
            path = shutil.which(exe)
            if path:
                return ShellProfile("bash", [path, "-c"], True, False, path)
        return ShellProfile("bash", ["/bin/sh", "-c"], True, False, "/bin/sh")

    if prefer_posix:
        # Prefer a full MSYS2 (has pacman -> can install SFML/SDL2, writable
        # prefix). Both bash shells run NON-login (`--noprofile --norc -c`) with
        # an explicit PATH: no /etc/post-install spam, faster per-command start.
        msys = _full_msys2()
        if msys:
            return ShellProfile("msys2", [msys, "--noprofile", "--norc", "-c"],
                                True, False, "MSYS2 (MINGW64)", _posix_env(msys))
        gb = _git_bash()
        if gb:
            return ShellProfile("git-bash", [gb, "--noprofile", "--norc", "-c"],
                                True, False, "Git Bash", _posix_env(gb))
        if _wsl_available():
            return ShellProfile("wsl", [shutil.which("wsl"), "-e", "bash", "-lc"],
                                True, True, "WSL")

    for exe in ("pwsh.exe", "powershell.exe"):
        path = shutil.which(exe)
        if path:
            return ShellProfile("powershell",
                                [path, "-NoLogo", "-NoProfile", "-Command"],
                                False, False, "PowerShell")
    return ShellProfile("cmd", [os.environ.get("COMSPEC", "cmd.exe"), "/c"],
                        False, False, "cmd.exe")


_PROFILE: Optional[ShellProfile] = None


def shell_profile(refresh: bool = False) -> ShellProfile:
    global _PROFILE
    if _PROFILE is None or refresh:
        _PROFILE = detect_shell()
        logger.info(f"Shell: {_PROFILE.describe()} via {' '.join(_PROFILE.argv[:1])}")
    return _PROFILE


def preferred_shell() -> List[str]:
    return shell_profile().argv


def prompt_environment_note() -> str:
    """
    Told to the model, so it stops writing bash on a PowerShell host.

    This is the piece that was missing: shell selection was fixed in code while
    the prompt still assumed POSIX, so the model happily wrote `grep ... && ls`
    into cmd.exe.
    """
    p = shell_profile()
    lines = [f"Operating system: {sys.platform}. Shell: {p.describe()}."]
    if p.posix:
        lines.append("POSIX utilities are available, but prefer the built-in "
                     "grep/glob/ls/read tools - they are faster and consistent.")
    else:
        lines.append("This is NOT a POSIX shell. Do not use grep, ls, cat, sed, "
                     "rm or `&&` chaining. Use the built-in grep/glob/ls/read "
                     "tools for file work, and the shell only for project "
                     "commands such as pytest, npm test or cargo build.")
    if p.translate_paths:
        lines.append("Shell commands run inside WSL: host paths like C:\\x "
                     "appear as /mnt/c/x. The file tools still take host paths.")
    return " ".join(lines)


def console_encoding() -> str:
    if IS_WINDOWS:
        try:
            import ctypes
            cp = ctypes.windll.kernel32.GetConsoleOutputCP()
            if cp:
                return f"cp{cp}"
        except Exception:
            pass
        return locale.getpreferredencoding(False) or "cp1252"
    return "utf-8"


def _decode(data: bytes, encoding: str) -> str:
    for enc in (encoding, "utf-8", "latin-1"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


def _spawn_kwargs() -> Dict[str, Any]:
    """Isolate the child so the whole tree can be signalled later."""
    if IS_WINDOWS:
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


async def _kill_tree(process) -> None:
    """Terminate a process and everything it spawned."""
    if process is None or process.returncode is not None:
        return
    try:
        if IS_WINDOWS:
            killer = await asyncio.create_subprocess_exec(
                "taskkill", "/F", "/T", "/PID", str(process.pid),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL)
            await asyncio.wait_for(killer.wait(), timeout=10)
        else:
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
            try:
                await asyncio.wait_for(process.wait(), timeout=5)
            except asyncio.TimeoutError:
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError, asyncio.TimeoutError):
        pass
    except Exception as e:
        logger.debug(f"kill tree: {e}")
    finally:
        try:
            if process.returncode is None:
                process.kill()
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# Output buffering
# --------------------------------------------------------------------------- #

class Ring:
    """
    Keeps the head and tail of a stream and counts what fell out between.

    Truncating only the tail loses the error, which is usually at the end;
    truncating only the head loses the command that produced it.
    """

    def __init__(self, head_chars: int = 4000, tail_chars: int = 6000):
        self.head_limit, self.tail_limit = head_chars, tail_chars
        self.head: List[str] = []
        self.tail: List[str] = []
        self.head_len = self.tail_len = self.dropped = 0

    def write(self, text: str):
        if self.head_len < self.head_limit:
            take = text[: self.head_limit - self.head_len]
            self.head.append(take)
            self.head_len += len(take)
            text = text[len(take):]
            if not text:
                return
        self.tail.append(text)
        self.tail_len += len(text)
        while self.tail_len > self.tail_limit and self.tail:
            gone = self.tail.pop(0)
            self.tail_len -= len(gone)
            self.dropped += len(gone)

    def value(self) -> str:
        head, tail = "".join(self.head), "".join(self.tail)
        if self.dropped:
            return f"{head}\n\n...[{self.dropped:,} characters omitted]...\n\n{tail}"
        return head + tail


# --------------------------------------------------------------------------- #
# Foreground execution
# --------------------------------------------------------------------------- #

@dataclass
class ShellResult:
    exit_code: Optional[int]
    stdout: str
    stderr: str
    duration: float
    timed_out: bool = False
    killed: bool = False
    command: str = ""

    def render(self) -> str:
        parts = []
        if self.timed_out:
            parts.append(f"Command timed out after {self.duration:.0f}s and its "
                         f"process tree was killed. Output up to that point:")
        else:
            parts.append(f"Exit Code: {self.exit_code}  ({self.duration:.1f}s)")
        if self.stdout.strip():
            parts.append(f"STDOUT:\n{self.stdout}")
        if self.stderr.strip():
            parts.append(f"STDERR:\n{self.stderr}")
        if not self.stdout.strip() and not self.stderr.strip():
            parts.append("(no output)")
        return "\n".join(parts)


async def _pump(stream, name: str, ring: Ring, encoding: str,
                on_output: OutputCallback):
    while True:
        chunk = await stream.read(4096)
        if not chunk:
            break
        text = _decode(chunk, encoding)
        ring.write(text)
        if on_output:
            try:
                res = on_output(name, text)
                if asyncio.iscoroutine(res):
                    await res
            except Exception:
                pass          # a failing UI callback must not kill the command


async def run(command: str, cwd: Optional[str] = None, timeout: float = 120.0,
              env: Optional[Dict[str, str]] = None, use_shell: bool = True,
              argv: Optional[List[str]] = None,
              on_output: OutputCallback = None) -> ShellResult:
    """
    Run a command to completion, streaming output as it arrives.

    argv runs without a shell, which is what the command policy wants whenever
    the line has no shell metacharacters - nothing can be reinterpreted after
    it was approved.
    """
    started = time.monotonic()

    # Windows-cmd `cd /d <path>` reaches a POSIX bash here, where `/d` is a stray
    # argument -> "cd: too many arguments". `/d` only means "also change drive",
    # which bash's cd does anyway via the absolute path, so drop it for POSIX
    # shells. A frequent model slip; rewriting it saves a wasted, confusing turn.
    if use_shell and shell_profile().posix and "/d" in command.lower():
        import re as _re
        command = _re.sub(r"(^|[;&|]\s*)cd\s+/d\s+", r"\1cd ", command, flags=_re.I)

    # On a host with no POSIX shell, serve the common utilities from Python
    # rather than failing. The model will reach for `cat`/`grep`/`head` however
    # firmly the prompt discourages it, and a failed turn costs more than this.
    if use_shell and not shell_profile().posix:
        try:
            from thinking.portable_cmds import run_portable, can_handle
            if can_handle(command):
                pr = run_portable(command, cwd=cwd)
                if pr.handled:
                    if on_output and pr.stdout:
                        try:
                            res = on_output("stdout", pr.stdout)
                            if asyncio.iscoroutine(res):
                                await res
                        except Exception:
                            pass
                    logger.debug(f"Served portably (no POSIX shell): {command}")
                    return ShellResult(pr.exit_code, pr.stdout, pr.stderr,
                                       time.monotonic() - started, command=command)
        except Exception as e:
            logger.debug(f"Portable fallback declined: {e}")

    encoding = console_encoding()
    out, err = Ring(), Ring()
    # the shell profile's env (explicit PATH + MSYSTEM for non-login bash) sits
    # under any caller override; its PATH already includes the original PATH
    full_env = {**os.environ, **shell_profile().env, **(env or {})}
    # stop tools colouring output that only a model will read
    full_env.setdefault("NO_COLOR", "1")
    full_env.setdefault("TERM", "dumb")
    full_env.setdefault("PYTHONUNBUFFERED", "1")

    try:
        if argv and not use_shell:
            process = await asyncio.create_subprocess_exec(
                *argv, cwd=cwd, env=full_env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                stdin=asyncio.subprocess.DEVNULL, **_spawn_kwargs())
        else:
            profile = shell_profile()
            shell = profile.argv
            run_cwd = to_wsl_path(cwd) if (profile.translate_paths and cwd) else cwd
            if profile.translate_paths and run_cwd:
                command = f"cd {run_cwd!r} && {command}"
                run_cwd = None
            process = await asyncio.create_subprocess_exec(
                *shell, command, cwd=run_cwd, env=full_env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                stdin=asyncio.subprocess.DEVNULL, **_spawn_kwargs())
    except FileNotFoundError as e:
        return ShellResult(127, "", f"command not found: {e}",
                           time.monotonic() - started, command=command)
    except Exception as e:
        return ShellResult(1, "", f"could not start command: {e}",
                           time.monotonic() - started, command=command)

    pumps = asyncio.gather(_pump(process.stdout, "stdout", out, encoding, on_output),
                           _pump(process.stderr, "stderr", err, encoding, on_output))
    timed_out = False
    try:
        await asyncio.wait_for(asyncio.gather(pumps, process.wait()), timeout=timeout)
    except asyncio.TimeoutError:
        timed_out = True
        await _kill_tree(process)
        pumps.cancel()
        try:
            await pumps
        except (asyncio.CancelledError, Exception):
            pass

    return ShellResult(
        exit_code=process.returncode, stdout=out.value(), stderr=err.value(),
        duration=time.monotonic() - started, timed_out=timed_out,
        killed=timed_out, command=command)


# --------------------------------------------------------------------------- #
# Background processes
# --------------------------------------------------------------------------- #

@dataclass
class BackgroundJob:
    id: str
    command: str
    process: Any
    out: Ring = field(default_factory=Ring)
    err: Ring = field(default_factory=Ring)
    started: float = field(default_factory=time.monotonic)
    task: Any = None

    @property
    def running(self) -> bool:
        return self.process.returncode is None

    def status(self) -> str:
        state = "running" if self.running else f"exited ({self.process.returncode})"
        return (f"[{self.id}] {self.command}\n"
                f"  {state}, {time.monotonic() - self.started:.0f}s\n"
                f"{self.out.value()}"
                + (f"\nSTDERR:\n{self.err.value()}" if self.err.value().strip() else ""))


class BackgroundJobs:
    """
    Long-lived processes: dev servers, watchers, tailed logs.

    Previously impossible - every command had to finish inside the timeout, so
    the agent could never start a server and then test against it.
    """

    def __init__(self):
        self.jobs: Dict[str, BackgroundJob] = {}

    async def start(self, command: str, cwd: Optional[str] = None,
                    env: Optional[Dict[str, str]] = None) -> BackgroundJob:
        encoding = console_encoding()
        full_env = {**os.environ, **(env or {}), "NO_COLOR": "1",
                    "PYTHONUNBUFFERED": "1"}
        shell = preferred_shell()
        process = await asyncio.create_subprocess_exec(
            *shell, command, cwd=cwd, env=full_env,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            stdin=asyncio.subprocess.DEVNULL, **_spawn_kwargs())
        job = BackgroundJob(id=uuid.uuid4().hex[:6], command=command, process=process)
        job.task = asyncio.gather(
            _pump(process.stdout, "stdout", job.out, encoding, None),
            _pump(process.stderr, "stderr", job.err, encoding, None))
        self.jobs[job.id] = job
        logger.info(f"Background job [{job.id}] started: {command}")
        return job

    def get(self, job_id: str) -> Optional[BackgroundJob]:
        return self.jobs.get(job_id)

    def list(self) -> str:
        if not self.jobs:
            return "No background jobs."
        return "\n".join(
            f"[{j.id}] {'running' if j.running else 'exited'}  {j.command}"
            for j in self.jobs.values())

    async def stop(self, job_id: str) -> str:
        job = self.jobs.get(job_id)
        if not job:
            return f"No background job [{job_id}]."
        await _kill_tree(job.process)
        if job.task:
            job.task.cancel()
        self.jobs.pop(job_id, None)
        return f"Stopped [{job_id}] {job.command}"

    async def stop_all(self):
        for job_id in list(self.jobs):
            await self.stop(job_id)
