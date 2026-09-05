"""
A portable implementation of the shell utilities a coding agent actually uses.

The problem: on a Windows host with no Git Bash and no WSL, the shell is
PowerShell or cmd.exe, and `cat`, `grep`, `head`, `wc` simply do not exist.
Telling the model not to use them helps, but models trained overwhelmingly on
Linux will reach for them anyway, and every one of those is a wasted turn.

So rather than fail, serve them. These are implemented in Python, behave
identically on all three platforms, and never depend on what is installed:

    cat  ls  pwd  echo  head  tail  wc  grep  find  which  sort  uniq
    cut  tr  basename  dirname  true  false  sed (s/// and -n Np only)

Linear pipelines work: `grep -n def app.py | head -20`.

This is deliberately NOT a shell. There are no variables, globs are handled
per-command, and anything that writes is refused - writing goes through the
edit tools, which are transactional and sandboxed. If a command cannot be
served here it falls through to the real shell, which is the right outcome:
`pytest`, `npm test` and `cargo build` are the shell's actual job.
"""
from __future__ import annotations

import fnmatch
import glob as _glob
import io
import os
import re
import shutil
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

from security import is_within        # stdlib-only module, no import cycle

MAX_OUTPUT = 200_000


class PortablePathError(Exception):
    """A path argument that resolves outside the workspace sandbox."""
    def __init__(self, path: str):
        super().__init__(f"{path!r} is outside the project directory")


@dataclass
class PortableResult:
    exit_code: int
    stdout: str
    stderr: str
    handled: bool = True


def _tokenize(command: str) -> Optional[List[List[str]]]:
    """Split into a pipeline of argv lists. None if the line is not simple."""
    import shlex
    if any(ch in command for ch in ("$", "`", ">", "<", "&", ";", "\n")):
        return None                     # redirection, substitution, chaining
    stages = []
    for part in command.split("|"):
        part = part.strip()
        if not part:
            return None
        try:
            argv = shlex.split(part, posix=(os.name != "nt"))
        except ValueError:
            return None
        if os.name == "nt":
            argv = [a.strip('"') for a in argv]
        if not argv:
            return None
        stages.append(argv)
    return stages


def _paths(args: List[str], cwd: str) -> List[str]:
    """
    Resolve path arguments against the workspace, refusing any that escape it.

    These Python-served utilities (`cat`, `grep`, `head`, `find`, ...) are the
    fallback on a host with no POSIX shell, and they had NO containment: an
    absolute path (`cat /etc/passwd`) or an upward-traversing one
    (`grep x ../../secret`) was read straight off disk, bypassing the sandbox
    every structured tool goes through. `cwd` is the resolved workspace root
    (the executor passes it in), so anything outside it is refused.
    """
    out = []
    for a in args:
        if any(c in a for c in "*?["):
            # a glob: keep only matches inside the workspace (an out-of-project
            # glob simply yields nothing rather than erroring)
            for m in sorted(_glob.glob(os.path.join(cwd, a))):
                if is_within(cwd, m):
                    out.append(m)
        else:
            p = os.path.join(cwd, a) if not os.path.isabs(a) else a
            if not is_within(cwd, p):
                raise PortablePathError(a)
            out.append(p)
    return out


def _read(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def _flags(argv: List[str]) -> Tuple[List[str], List[str]]:
    flags = [a for a in argv[1:] if a.startswith("-") and a != "-"]
    rest = [a for a in argv[1:] if not a.startswith("-") or a == "-"]
    return flags, rest


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #

def _cmd_cat(argv, stdin, cwd):
    flags, rest = _flags(argv)
    if not rest:
        return 0, stdin, ""
    out, err = [], []
    for p in _paths(rest, cwd):
        try:
            out.append(_read(p))
        except OSError as e:
            err.append(f"cat: {os.path.basename(p)}: {e.strerror}")
    return (1 if err else 0), "".join(out), "\n".join(err)


def _cmd_ls(argv, stdin, cwd):
    flags, rest = _flags(argv)
    targets = _paths(rest, cwd) or [cwd]
    show_all = any("a" in f for f in flags)
    long = any("l" in f for f in flags)
    out, err = [], []
    for t in targets:
        try:
            if os.path.isfile(t):
                out.append(os.path.basename(t)); continue
            names = sorted(os.listdir(t))
        except OSError as e:
            err.append(f"ls: {t}: {e.strerror}"); continue
        if not show_all:
            names = [n for n in names if not n.startswith(".")]
        if long:
            for n in names:
                full = os.path.join(t, n)
                try:
                    st = os.stat(full)
                    kind = "d" if os.path.isdir(full) else "-"
                    out.append(f"{kind} {st.st_size:>10} "
                               f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(st.st_mtime))} {n}")
                except OSError:
                    out.append(n)
        else:
            out.extend(names)
    return (1 if err else 0), "\n".join(out) + ("\n" if out else ""), "\n".join(err)


def _cmd_echo(argv, stdin, cwd):
    return 0, " ".join(argv[1:]) + "\n", ""


def _cmd_pwd(argv, stdin, cwd):
    return 0, cwd + "\n", ""


def _cmd_head(argv, stdin, cwd):
    flags, rest = _flags(argv)
    n = 10
    for i, a in enumerate(argv[1:]):
        if a == "-n" and i + 2 < len(argv) + 1:
            try: n = int(argv[i + 2])
            except (ValueError, IndexError): pass
        elif re.fullmatch(r"-\d+", a):
            n = int(a[1:])
    rest = [r for r in rest if not r.isdigit()]
    text = "".join(_read(p) for p in _paths(rest, cwd)) if rest else stdin
    return 0, "".join(text.splitlines(keepends=True)[:n]), ""


def _cmd_tail(argv, stdin, cwd):
    flags, rest = _flags(argv)
    n = 10
    for i, a in enumerate(argv[1:]):
        if a == "-n":
            try: n = int(argv[i + 2])
            except (ValueError, IndexError): pass
        elif re.fullmatch(r"-\d+", a):
            n = int(a[1:])
    rest = [r for r in rest if not r.isdigit()]
    text = "".join(_read(p) for p in _paths(rest, cwd)) if rest else stdin
    return 0, "".join(text.splitlines(keepends=True)[-n:]), ""


def _cmd_wc(argv, stdin, cwd):
    flags, rest = _flags(argv)
    text = "".join(_read(p) for p in _paths(rest, cwd)) if rest else stdin
    lines, words, chars = text.count("\n"), len(text.split()), len(text)
    if any("l" in f for f in flags):  return 0, f"{lines}\n", ""
    if any("w" in f for f in flags):  return 0, f"{words}\n", ""
    if any("c" in f for f in flags):  return 0, f"{chars}\n", ""
    return 0, f"{lines} {words} {chars}\n", ""


def _cmd_grep(argv, stdin, cwd):
    flags, rest = _flags(argv)
    joined = "".join(flags)
    ignore = "i" in joined
    invert = "v" in joined
    number = "n" in joined
    recurse = "r" in joined or "R" in joined
    names_only = "l" in joined
    count_only = "c" in joined
    if not rest:
        return 2, "", "grep: no pattern"
    pattern, targets = rest[0], rest[1:]
    try:
        rx = re.compile(pattern, re.IGNORECASE if ignore else 0)
    except re.error as e:
        return 2, "", f"grep: bad pattern: {e}"

    def scan(text, label=""):
        hits = []
        for i, line in enumerate(text.splitlines(), 1):
            if bool(rx.search(line)) != invert:
                prefix = f"{label}:" if label else ""
                hits.append(f"{prefix}{i}:{line}" if number else f"{prefix}{line}")
        return hits

    out, matched_files = [], []
    if not targets:
        out = scan(stdin)
    else:
        files = []
        for t in _paths(targets, cwd):
            if os.path.isdir(t):
                if recurse:
                    for root, dirs, names in os.walk(t):
                        dirs[:] = [d for d in dirs if d not in
                                   (".git", "node_modules", "__pycache__", ".venv")]
                        files += [os.path.join(root, n) for n in names]
                else:
                    out.append(f"grep: {t}: Is a directory")
            else:
                files.append(t)
        multi = len(files) > 1 or recurse
        for f in files:
            try:
                text = _read(f)
            except OSError:
                continue
            hits = scan(text, os.path.relpath(f, cwd) if multi else "")
            if hits:
                matched_files.append(os.path.relpath(f, cwd))
                out += hits
    if names_only:
        return (0 if matched_files else 1), "\n".join(matched_files) + "\n", ""
    if count_only:
        return (0 if out else 1), f"{len(out)}\n", ""
    return (0 if out else 1), "\n".join(out) + ("\n" if out else ""), ""


def _cmd_find(argv, stdin, cwd):
    root = cwd
    name = None
    args = argv[1:]
    if args and not args[0].startswith("-"):
        cand = os.path.join(cwd, args[0]) if not os.path.isabs(args[0]) else args[0]
        # `find` builds its own root instead of going through _paths, so it
        # needs the same containment or `find / -name '*.pem'` walks the whole
        # filesystem.
        if not is_within(cwd, cand):
            return 2, "", f"find: {args[0]}: outside the project directory"
        root = cand
        args = args[1:]
    for i, a in enumerate(args):
        if a in ("-name", "-iname") and i + 1 < len(args):
            name = args[i + 1]
    hits = []
    for r, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in
                   (".git", "node_modules", "__pycache__", ".venv")]
        for n in names:
            if name is None or fnmatch.fnmatch(n, name):
                hits.append(os.path.relpath(os.path.join(r, n), cwd))
    return 0, "\n".join(sorted(hits)) + ("\n" if hits else ""), ""


def _cmd_which(argv, stdin, cwd):
    out = [shutil.which(a) or "" for a in argv[1:]]
    found = [o for o in out if o]
    return (0 if found else 1), "\n".join(found) + ("\n" if found else ""), ""


def _cmd_sort(argv, stdin, cwd):
    flags, rest = _flags(argv)
    text = "".join(_read(p) for p in _paths(rest, cwd)) if rest else stdin
    lines = text.splitlines()
    joined = "".join(flags)
    lines.sort(key=lambda s: s.lower() if "f" in joined else s,
               reverse="r" in joined)
    if "u" in joined:
        seen, uniq = set(), []
        for l in lines:
            if l not in seen:
                seen.add(l); uniq.append(l)
        lines = uniq
    return 0, "\n".join(lines) + ("\n" if lines else ""), ""


def _cmd_uniq(argv, stdin, cwd):
    flags, rest = _flags(argv)
    text = "".join(_read(p) for p in _paths(rest, cwd)) if rest else stdin
    out, prev = [], object()
    counts = []
    for line in text.splitlines():
        if line == prev:
            counts[-1] += 1
        else:
            out.append(line); counts.append(1); prev = line
    if any("c" in f for f in flags):
        return 0, "".join(f"{c:>7} {l}\n" for c, l in zip(counts, out)), ""
    return 0, "\n".join(out) + ("\n" if out else ""), ""


def _cmd_cut(argv, stdin, cwd):
    flags, rest = _flags(argv)
    delim, fields = "\t", None
    for i, a in enumerate(argv[1:], 1):
        if a.startswith("-d"):
            delim = a[2:] or (argv[i + 1] if i + 1 < len(argv) else "\t")
        if a.startswith("-f"):
            fields = a[2:] or (argv[i + 1] if i + 1 < len(argv) else "1")
    text = "".join(_read(p) for p in _paths(rest, cwd)) if rest else stdin
    if not fields:
        return 0, text, ""
    idx = []
    for part in fields.split(","):
        if "-" in part:
            a, b = part.split("-"); idx += list(range(int(a), int(b) + 1))
        elif part.isdigit():
            idx.append(int(part))
    out = []
    for line in text.splitlines():
        cols = line.split(delim)
        out.append(delim.join(cols[i - 1] for i in idx if 0 < i <= len(cols)))
    return 0, "\n".join(out) + ("\n" if out else ""), ""


def _cmd_sed(argv, stdin, cwd):
    """Only `s/a/b/[g]` and `-n Np`. Anything else falls through to a real shell."""
    flags, rest = _flags(argv)
    if not rest:
        return 2, "", "sed: nothing to do"
    if any(f.startswith("-i") for f in flags):
        # In-place editing is refused LOUDLY. Returning 0 with the substituted
        # text on stdout and no write would look like success to the model.
        return 2, "", ("sed -i is not available here. Use the aeve_edit tool to "
                       "change a file: it is scoped, checked and reversible, "
                       "whereas sed -i rewrites the whole file in place.")
    script, files = rest[0], rest[1:]
    text = "".join(_read(p) for p in _paths(files, cwd)) if files else stdin
    m = re.match(r"^s(.)(.*?)\1(.*?)\1([gi]*)$", script)
    if m:
        _, pat, rep, mods = m.groups()
        rx = re.compile(pat, re.IGNORECASE if "i" in mods else 0)
        return 0, rx.sub(rep.replace("\\1", r"\1"), text,
                         count=0 if "g" in mods else 1), ""
    m = re.match(r"^(\d+)p$", script)
    if m and any("n" in f for f in flags):
        n = int(m.group(1)); lines = text.splitlines()
        return 0, (lines[n - 1] + "\n") if 0 < n <= len(lines) else "", ""
    return 2, "", ("sed: only s/a/b/ and -n Np are supported here; "
                   "use the aeve_edit tool to change files")


def _cmd_basename(argv, stdin, cwd):
    return 0, "\n".join(os.path.basename(a) for a in argv[1:]) + "\n", ""


def _cmd_dirname(argv, stdin, cwd):
    return 0, "\n".join(os.path.dirname(a) or "." for a in argv[1:]) + "\n", ""


HANDLERS: Dict[str, Callable] = {
    "cat": _cmd_cat, "type": _cmd_cat, "ls": _cmd_ls, "dir": _cmd_ls,
    "echo": _cmd_echo, "pwd": _cmd_pwd, "head": _cmd_head, "tail": _cmd_tail,
    "wc": _cmd_wc, "grep": _cmd_grep, "egrep": _cmd_grep, "rg": _cmd_grep,
    "find": _cmd_find, "which": _cmd_which, "where": _cmd_which,
    "sort": _cmd_sort, "uniq": _cmd_uniq, "cut": _cmd_cut, "sed": _cmd_sed,
    "basename": _cmd_basename, "dirname": _cmd_dirname,
    "true": lambda a, s, c: (0, "", ""), "false": lambda a, s, c: (1, "", ""),
}


def can_handle(command: str) -> bool:
    stages = _tokenize(command)
    if not stages:
        return False
    return all(os.path.basename(s[0]).lower().removesuffix(".exe") in HANDLERS
               for s in stages)


def run_portable(command: str, cwd: Optional[str] = None) -> PortableResult:
    """Serve a simple POSIX pipeline from Python. handled=False means fall through."""
    cwd = cwd or os.getcwd()
    stages = _tokenize(command)
    if not stages:
        return PortableResult(0, "", "", handled=False)

    stdin, code, stderr = "", 0, ""
    for argv in stages:
        name = os.path.basename(argv[0]).lower().removesuffix(".exe")
        fn = HANDLERS.get(name)
        if fn is None:
            return PortableResult(0, "", "", handled=False)
        try:
            code, stdin, err = fn(argv, stdin, cwd)
        except Exception as e:
            return PortableResult(1, "", f"{name}: {e}")
        if err:
            stderr = (stderr + "\n" + err).strip()
        if len(stdin) > MAX_OUTPUT:
            stdin = stdin[:MAX_OUTPUT] + "\n...[output truncated]..."
    return PortableResult(code, stdin, stderr)
