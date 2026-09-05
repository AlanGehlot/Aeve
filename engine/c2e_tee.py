"""
c2e_tee — show output and append it to a log, in UTF-8, on any Windows.

    somecommand 2>&1 | python -u c2e_tee.py logs\\diag.log

WHY NOT PowerShell
    `Tee-Object -Encoding utf8` is PowerShell 7+. On Windows PowerShell 5.1 --
    still the default `powershell.exe` on most machines -- that parameter does
    not exist, so the whole pipeline fails and every stage vanishes from both
    the screen and the log. Without `-Encoding` it works but writes UTF-16,
    which makes the log a binary blob to every text tool.

    Python is already required to run any of this, so it is the dependency with
    the fewest ways to be wrong.
"""
from __future__ import annotations

import io
import sys


def run(path: str, cmd: list) -> int:
    """Run `cmd`, stream its output to screen and log, and RETURN ITS EXIT CODE.

    This mode exists because of how cmd.exe pipes work: after `foo | tee`,
    `errorlevel` is the TEE's exit code, not foo's. So a batch file that pipes
    every stage through a tee can never notice a stage failing -- which is
    precisely how a regression suite ran, failed, and left no trace in the log
    or on the screen. Running the child here makes the exit code real.
    """
    import subprocess
    try:
        # bufsize=0: the pipe is read in binary and decoded here, and
        # bufsize=1 (line buffering) is meaningless in binary mode -- Python
        # warns and silently uses the default block buffer, which turns a live
        # progress bar into a several-second stutter.
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, bufsize=0)
    except OSError as e:
        sys.stderr.write(f"c2e_tee: cannot run {cmd[0]!r}: {e}\n")
        return 127
    out = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace",
                           write_through=True)
    with open(path, "a", encoding="utf-8", errors="replace") as fh:
        src = io.TextIOWrapper(p.stdout, encoding="utf-8", errors="replace")
        for line in src:
            out.write(line)
            fh.write(line)
            fh.flush()
    rc = p.wait()
    if rc != 0:
        msg = f"[exit {rc}] {' '.join(cmd[:3])}\n"
        out.write(msg)
        with open(path, "a", encoding="utf-8", errors="replace") as fh:
            fh.write(msg)
    return rc


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: python -u c2e_tee.py <logfile> -- <command> [args...]\n"
              "   or: <command> | python -u c2e_tee.py <logfile>",
              file=sys.stderr)
        return 2
    path = sys.argv[1]
    if "--" in sys.argv[2:]:
        i = sys.argv.index("--", 2)
        cmd = sys.argv[i + 1:]
        if cmd:
            return run(path, cmd)
    # errors="replace" throughout: a stray byte from cargo or a subprocess must
    # never kill the run that is producing the log.
    src = io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8", errors="replace")
    out = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace",
                           write_through=True)
    try:
        with open(path, "a", encoding="utf-8", errors="replace") as fh:
            for line in src:
                out.write(line)
                fh.write(line)
                fh.flush()          # a killed run must still leave a full log
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
