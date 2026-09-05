"""First-class diagnosis tools: git_bisect and probe.

Both were possible through bash, but a tool the model has to hand-assemble from
shell fragments is a tool it does not reach for. These make the two hardest
debugging moves single calls with the fiddly, dangerous parts handled:

  git_bisect  — binary-search history to the commit that introduced a regression,
                driven by a test command. Refuses on a dirty tree and ALWAYS runs
                `git bisect reset` afterwards, so the working tree is never left
                mid-bisect on a detached HEAD.

  probe       — runtime x-ray: inject a temporary logger at a symbol, run the code
                path, capture the values, and ALWAYS restore the file. The edit is
                snapshotted in memory and rolled back in a finally, so a failed or
                timed-out run cannot leave instrumentation behind.

Everything returns a plain string the model reads; nothing here raises into the
ReAct loop.
"""
from __future__ import annotations

import os
import re
import shutil
import asyncio
import subprocess
from typing import List, Optional, Tuple

try:
    from memory.logger import get_logger
    logger = get_logger(__name__)
except Exception:                                    # pragma: no cover
    import logging
    logger = logging.getLogger(__name__)


def _run(argv: List[str], cwd: str, timeout: float, env: Optional[dict] = None) -> Tuple[int, str, str]:
    """One subprocess, captured. Returns (rc, stdout, stderr); rc = -1 on timeout,
    -2 if the executable is missing."""
    run_env = None
    if env:
        run_env = os.environ.copy()
        run_env.update(env)
    try:
        p = subprocess.run(argv, cwd=cwd, capture_output=True, text=True,
                           timeout=timeout, env=run_env)
        return p.returncode, p.stdout or "", p.stderr or ""
    except subprocess.TimeoutExpired:
        return -1, "", f"timed out after {timeout:.0f}s"
    except FileNotFoundError as e:
        return -2, "", str(e)


async def _arun(argv: List[str], cwd: str, timeout: float,
                env: Optional[dict] = None) -> Tuple[int, str, str]:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, lambda: _run(argv, cwd, timeout, env))


# Across a bisect's many checkouts, Python can reuse a stale __pycache__/*.pyc
# when the source's (mtime, size) collide — and a one-character regression
# (a + b -> a - b) is the SAME size, so this really happens and poisons the
# result. Disabling bytecode writes for the test process avoids it.
_NO_PYC = {"PYTHONDONTWRITEBYTECODE": "1"}


# --------------------------------------------------------------------------- #
# git_bisect
# --------------------------------------------------------------------------- #
async def git_bisect(good_ref: str, bad_ref: str = "HEAD",
                     test_cmd: Optional[str] = None, workspace: str = ".",
                     max_seconds: float = 600.0) -> str:
    good_ref = (good_ref or "").strip()
    bad_ref = (bad_ref or "HEAD").strip()
    test_cmd = (test_cmd or "").strip()
    if not good_ref:
        return "Error: git_bisect needs a 'good_ref' — a commit/tag/branch known to WORK."
    if not test_cmd:
        return ("Error: git_bisect needs a 'test_cmd' that EXITS 0 when the code is good and "
                "non-zero when the bug is present (e.g. `pytest -q tests/test_move.py`).")
    if shutil.which("git") is None:
        return "Error: git is not installed on this system."

    rc, out, _ = await _arun(["git", "rev-parse", "--is-inside-work-tree"], workspace, 15)
    if rc != 0 or "true" not in out:
        return f"Error: {workspace} is not inside a git work tree; cannot bisect."

    rc, dirty, _ = await _arun(["git", "status", "--porcelain"], workspace, 15)
    if dirty.strip():
        return ("Error: the working tree has uncommitted changes. git bisect checks out old "
                "commits and would clobber them — commit or stash first, then bisect.")

    for ref in (good_ref, bad_ref):
        rc, _, err = await _arun(["git", "rev-parse", "--verify", f"{ref}^{{commit}}"], workspace, 15)
        if rc != 0:
            return f"Error: '{ref}' is not a valid commit in this repo ({err.strip()})."

    # A python one-liner runs the test command through the OS shell and forwards its
    # exit code — portable across Windows/Unix without depending on `sh` being on PATH.
    runner = ("import subprocess,sys; "
              f"sys.exit(subprocess.call({test_cmd!r}, shell=True))")

    await _arun(["git", "bisect", "reset"], workspace, 20)          # clear any prior bisect
    try:
        rc, o, e = await _arun(["git", "bisect", "start"], workspace, 20)
        if rc != 0:
            return f"Error: could not start bisect ({e.strip() or o.strip()})."
        await _arun(["git", "bisect", "bad", bad_ref], workspace, 20)
        rc, o, e = await _arun(["git", "bisect", "good", good_ref], workspace, 20)
        if rc != 0:
            return (f"Error: `git bisect good {good_ref}` failed ({e.strip() or o.strip()}). "
                    f"Is good_ref actually an ancestor of bad_ref?")
        rc, o, e = await _arun(["git", "bisect", "run", "python", "-c", runner],
                               workspace, max_seconds, env=_NO_PYC)
        combined = (o or "") + ("\n" + e if e else "")
        if rc == -1:
            return (f"Error: bisect exceeded {max_seconds:.0f}s and was stopped (tree restored). "
                    f"Narrow the range or use a faster test_cmd.\n\n{combined[-800:]}")
        m = re.search(r"([0-9a-f]{7,40}) is the first bad commit", combined)
        if not m:
            return ("Bisect finished but did not name a first-bad commit. This usually means "
                    "the test_cmd did not flip from pass→fail across the range (both ends look "
                    f"the same to it). Raw output:\n\n{combined[-1200:]}")
        culprit = m.group(1)
        rc2, show, _ = await _arun(
            ["git", "show", "-s", "--format=%h  %an  %ad%n%s", culprit], workspace, 15)
        rc3, stat, _ = await _arun(["git", "show", "--stat", "--format=", culprit], workspace, 15)
        stat = "\n".join(stat.splitlines()[:25])
        return (f"First bad commit: {culprit}\n{show.strip()}\n\nFiles it changed:\n{stat.strip()}\n\n"
                f"This is the commit that introduced the regression your test_cmd detects. "
                f"Read its diff (`git show {culprit[:12]}`) to see what changed.")
    finally:
        await _arun(["git", "bisect", "reset"], workspace, 20)      # ALWAYS restore HEAD


# --------------------------------------------------------------------------- #
# probe
# --------------------------------------------------------------------------- #
def _split_exprs(expr: str) -> List[str]:
    """Split 'a, b.c, f(x)' into top-level expressions, not breaking on commas
    inside brackets/parens."""
    out, depth, cur = [], 0, ""
    for ch in expr or "":
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            if cur.strip():
                out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


def _probe_block(indent: str, exprs: List[str], symbol: str) -> str:
    lines = []
    for e in exprs:
        e_lit = e.replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f"{indent}try:")
        lines.append(f'{indent}    __import__("sys").stderr.write('
                     f'"[AEVE-PROBE] {symbol} :: {e_lit} = " + repr(({e})) + "\\n")')
        lines.append(f"{indent}except Exception as _aeve_e:")
        lines.append(f'{indent}    __import__("sys").stderr.write('
                     f'"[AEVE-PROBE] {symbol} :: {e_lit} ERR " + repr(_aeve_e) + "\\n")')
    return "\n".join(lines) + "\n"


def _inject_python_probe(source: str, symbol: str, exprs: List[str]):
    """Insert probe statements at the top of `symbol`'s body (after any docstring).
    Returns (new_source, None) or (None, reason)."""
    try:
        from aeve_anchor.symbol_table import SymbolTable
        table = SymbolTable(source, "python")
    except Exception as e:
        return None, f"could not parse the file ({e})"
    unit = None
    for u in table.markers.values():
        qn = getattr(u, "qualified_name", "") or ""
        if qn == symbol or qn.split(".")[-1] == symbol:
            unit = u
            break
    if not unit or not getattr(unit, "node", None):
        return None, (f"symbol '{symbol}' was not found as a definition in this file "
                      f"(try the qualified name, e.g. ClassName.method)")
    node = unit.node
    body = node.child_by_field_name("body") or next(
        (c for c in node.children if c.type == "block"), None)
    if body is None or not body.named_children:
        return None, "that symbol has no function body to probe"
    stmts = body.named_children
    target = stmts[0]
    # A leading docstring should stay first: probe goes AFTER it. Depending on the
    # tree-sitter-python version the docstring is either a bare `string` statement
    # or an `expression_statement` wrapping a string — handle both.
    def _is_docstring(s):
        if s.type in ("string", "concatenated_string"):
            return True
        return (s.type == "expression_statement" and s.named_children
                and s.named_children[0].type in ("string", "concatenated_string"))
    if len(stmts) > 1 and _is_docstring(stmts[0]):
        target = stmts[1]
    row, col = target.start_point
    if row == node.start_point[0]:
        return None, "one-line function body; probe needs a normal multi-line function"
    indent = " " * col
    src_bytes = source.encode("utf-8")
    line_start = target.start_byte - col                          # start of indentation
    block = _probe_block(indent, exprs, symbol).encode("utf-8")
    new_bytes = src_bytes[:line_start] + block + src_bytes[line_start:]
    return new_bytes.decode("utf-8"), None


async def probe(file: str, symbol: str, expr: str, run_cmd: Optional[str] = None,
                lang: str = "python", workspace: str = ".", timeout: float = 120.0) -> str:
    symbol = (symbol or "").strip()
    expr = (expr or "").strip()
    if not file or not symbol or not expr:
        return "Error: probe requires 'file', 'symbol', and 'expr'."
    if (lang or "python").lower() != "python":
        return (f"Error: probe currently instruments Python only (got lang='{lang}'). "
                f"For other languages, add a temporary log line with aeve_edit, run it, "
                f"then revert.")
    if not os.path.exists(file):
        return f"Error: file {file} not found."
    exprs = _split_exprs(expr)
    if not exprs:
        return "Error: no expressions to probe."
    try:
        with open(file, "r", encoding="utf-8") as f:
            original = f.read()
    except OSError as e:
        return f"Error reading {file}: {e}"

    injected, why = _inject_python_probe(original, symbol, exprs)
    if injected is None:
        return f"Error: {why}."

    cmd = (run_cmd or "").strip() or f'python "{file}"'
    runner = ["python", "-c",
              f"import subprocess,sys; sys.exit(subprocess.call({cmd!r}, shell=True))"]
    captured = ""
    try:
        with open(file, "w", encoding="utf-8") as f:
            f.write(injected)
        rc, out, err = await _arun(runner, workspace, timeout, env=_NO_PYC)
        captured = (out or "") + "\n" + (err or "")
    except Exception as e:
        return f"Error while running the probe: {e}"
    finally:
        try:
            with open(file, "w", encoding="utf-8") as f:
                f.write(original)                                  # ALWAYS revert
        except OSError as e:
            # We must not return from a finally block, as it silently discards
            # in-flight exceptions like KeyboardInterrupt or CancelledError.
            import logging
            logging.getLogger(__name__).error(
                f"CRITICAL: probe ran but could not restore {file} ({e}). The temporary "
                f"instrumentation may still be in the file — revert it with git.")

    hits = [ln for ln in captured.splitlines() if "[AEVE-PROBE]" in ln]
    rel = os.path.relpath(file, workspace) if workspace else file
    if not hits:
        tail = "\n".join(captured.strip().splitlines()[-15:])
        return (f"Probe injected into {symbol} ({rel}) and the file was reverted, but no probe "
                f"output was captured — the code path was not hit by `{cmd}`. Pass a run_cmd "
                f"that actually calls {symbol} (a test, or the entry point).\n\n"
                f"Run output (tail):\n{tail}" if tail.strip() else
                f"Probe injected into {symbol} ({rel}) and reverted, but {symbol} was never "
                f"called by `{cmd}`, so nothing was captured.")
    body = "\n".join(hits[:200])
    more = f"\n… (+{len(hits) - 200} more probe lines)" if len(hits) > 200 else ""
    return (f"Probed {symbol} in {rel} (file reverted afterward). Captured {len(hits)} "
            f"value(s) across the run:\n\n{body}{more}")
