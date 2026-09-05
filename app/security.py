"""
Aeve security layer.

Single place for the things that must not be got wrong: what shell commands may
run, which paths may be touched, who may talk to the local server, and where
API keys live.

Design notes worth keeping in mind if you change this file:

* Command policy analyses EVERY command in a shell line, not just the first.
  The old code classified with `shlex.split(cmd)[0]` and then executed through
  a shell, so `echo hi; sudo rm -rf /` was judged on `echo`. Classifying one
  thing and executing another is the bug class this module exists to close.

* Path checks use `os.path.commonpath` on fully resolved paths, never
  `startswith`. With root `/home/u/proj`, `startswith` happily accepts
  `/home/u/proj-private/secrets`.

* Nothing here is a sandbox. It is a policy layer: it decides what is allowed
  and what needs a human. Real isolation needs a container or a jail, and if
  you ever ship untrusted-repo support you will need one.
"""
from __future__ import annotations

import hmac
import os
import re
import secrets
import shlex
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

# --------------------------------------------------------------------------- #
# Platform
#
# Tokenisation and the danger tables are platform-specific and were not.
# shlex.split defaults to POSIX mode, where a backslash escapes the next
# character, so `type C:\Users\alan\file.txt` tokenised to
# ['type', 'C:Usersalanfile.txt'] - mangling every Windows path in both the
# policy check and the argv handed to exec.
# --------------------------------------------------------------------------- #

IS_WINDOWS = os.name == "nt"
IS_MACOS = sys.platform == "darwin"


def _split_args(text: str, windows: Optional[bool] = None) -> Optional[List[str]]:
    """Tokenise a command for the host platform."""
    win = IS_WINDOWS if windows is None else windows
    try:
        if win:
            # posix=False keeps backslashes intact; quotes stay on the tokens,
            # so strip them ourselves
            return [t.strip('"') for t in shlex.split(text, posix=False)]
        return shlex.split(text)
    except ValueError:
        return None


#: Public alias. The executor used to call shlex.split() directly in POSIX
#: mode, so `ls -la D:\Aeve\` raised ValueError("No escaped character") - the
#: trailing backslash parses as a dangling escape - and the model burned a full
#: round trip per retry discovering forward slashes by trial and error. Every
#: caller that turns a command string into argv must go through this so the
#: platform rules live in exactly one place. Returns None when the line cannot
#: be tokenised; the caller should then hand the raw string to a real shell,
#: which has its own (correct) parser.
split_command = _split_args


# --------------------------------------------------------------------------- #
# Command policy
# --------------------------------------------------------------------------- #

ALLOW = "allow"
CONFIRM = "confirm"
DENY = "deny"

# splits a shell line into separately-executed commands. `(?<!>)\|` keeps the
# `|` of a `>|` clobber-redirect attached to its command instead of splitting
# the target off into its own segment (which hid `echo x >| /etc/passwd`).
_SEGMENT = re.compile(r"\|\||&&|;|(?<!>)\||\n|&(?!>)")
# constructs whose contents we cannot statically analyse
_SUBSTITUTION = re.compile(r"`|\$\(|<\(|>\(")
_ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

# Shell reserved words and grouping tokens. These are NOT commands: a segment
# that begins with one has its real payload sitting further along, so judging
# the segment on its first token classifies `{`/`if`/`for` while a `sudo` or
# `rm` rides through untouched. `_head` strips them so classification anchors
# on the actual command. (This is the C-1 bypass: `{ sudo rm -rf /; }` used to
# classify ALLOW because its head was `{`.)
_SHELL_KEYWORDS = {
    "{", "}", "(", ")", "!", "[[", "]]", "[",
    "if", "then", "elif", "else", "fi",
    "for", "while", "until", "do", "done", "in",
    "case", "esac", "select", "function", "time",
    "coproc", "&&", "||", ";", ";;",
}

# Leading grouping characters that may be glued to the next token, e.g. the
# `(sudo` produced by tokenising `(sudo id)` in POSIX mode.
_LEADING_GROUP_CHARS = "({"

#: never run, regardless of approval - these are catastrophic and effectively
#: never what a coding agent legitimately wants
# A terminator that a root path can legitimately be followed by. The old
# patterns only accepted whitespace or end-of-string, so `rm -rf /;`, `rm -rf /*`
# and `rm -rf /|x` all slipped past this DENY tier down to CONFIRM. The precise
# root-delete detection now lives in the argv analysis in classify_command
# (which also catches split flags like `rm -r -f /`); these regexes are the
# whole-string backstop.
_ROOT_END = r"(?:\s|$|[;|&*'\"])"
DENY_PATTERNS: Sequence[Tuple[re.Pattern, str]] = (
    (re.compile(r"\brm\b.*\s(-[a-zA-Z]*[rR][a-zA-Z]*f|-[a-zA-Z]*f[a-zA-Z]*[rR])\s+/\*?" + _ROOT_END),
     "recursive delete of the filesystem root"),
    (re.compile(r"\bmkfs(\.|\s)"), "filesystem format"),
    (re.compile(r"\bdd\b.*\bof=/dev/"), "raw write to a block device"),
    (re.compile(r":\(\)\s*\{.*\|.*&.*\}\s*;?\s*:"), "fork bomb"),
    # Power control moved to argv-level (POWER_COMMANDS) so a search for the
    # word `shutdown`/`halt` in a repo is not a DENY with no approval path.
    (re.compile(r"\bchmod\b\s+(-[a-zA-Z]+\s+)*777\s+/\*?" + _ROOT_END), "world-writable root"),
    (re.compile(r"\b(curl|wget|fetch)\b[^|]*\|\s*(sudo\s+)?"
                r"(sh|bash|zsh|ksh|dash|ash|fish|python3?|perl|ruby|node|php)\b"),
     "piping a download into an interpreter"),
    (re.compile(r"\bhistory\s+-c\b"), "shell history wipe"),
    (re.compile(r">\s*/dev/(sd|nvme|disk)"), "raw write to a disk device"),
)

#: require explicit human approval
CONFIRM_COMMANDS = {
    "sudo": "runs as root",
    "su": "switches user",
    "doas": "runs as root",
    "shred": "irrecoverable delete",
    "systemctl": "changes system services",
    "service": "changes system services",
    "kill": "terminates processes",
    "killall": "terminates processes",
    "pkill": "terminates processes",
    "chown": "changes file ownership",
    "chmod": "changes file permissions",
    "mount": "changes mounts",
    "umount": "changes mounts",
    "crontab": "changes scheduled jobs",
    "docker": "controls containers",
    "podman": "controls containers",
    "kubectl": "controls a cluster",
    "terraform": "changes infrastructure",
    "ssh": "connects to a remote host",
    "scp": "copies to a remote host",
    "rsync": "can delete at the destination",
    "pkexec": "runs as root",
    "runuser": "runs as another user",
    "chroot": "changes the root directory",
    "unshare": "runs in new namespaces",
    "nsenter": "enters another process's namespaces",
    "setarch": "runs under an altered personality",
    "strace": "wraps and can shield another command",
    "ltrace": "wraps and can shield another command",
    "gdb": "can run arbitrary code in a debuggee",
}

#: (command, first-arg) pairs that need approval
CONFIRM_SUBCOMMANDS = {
    ("git", "push"): "publishes commits",
    ("git", "reset"): "can discard work",
    ("git", "clean"): "deletes untracked files",
    ("git", "checkout"): "can discard uncommitted changes",
    ("git", "restore"): "can discard uncommitted changes",
    ("npm", "publish"): "publishes a package",
    ("yarn", "publish"): "publishes a package",
    ("pnpm", "publish"): "publishes a package",
    ("cargo", "publish"): "publishes a crate",
    ("twine", "upload"): "publishes a package",
    ("pip", "install"): "installs software",
    ("pip3", "install"): "installs software",
    ("npm", "install"): "installs software",
    ("brew", "install"): "installs software",
    ("apt", "install"): "installs software",
    ("apt-get", "install"): "installs software",
}

#: commands that modify the filesystem or repository state. Refused outright
#: while the agent is in a read-only phase, where it is supposed to be looking
#: rather than touching.
MUTATING_COMMANDS = {
    "rm", "mv", "cp", "mkdir", "rmdir", "touch", "ln", "install", "truncate",
    "chmod", "chown", "shred", "dd", "tee", "patch", "unzip", "tar",
}
MUTATING_SUBCOMMANDS = {
    ("git", "commit"), ("git", "add"), ("git", "checkout"), ("git", "merge"),
    ("git", "rebase"), ("git", "reset"), ("git", "clean"), ("git", "apply"),
    ("git", "restore"), ("git", "stash"), ("npm", "install"), ("pip", "install"),
    ("make", "install"),
}

#: Windows. cmd.exe and PowerShell share a namespace here because a command
#: line may invoke either, and `powershell -Command "..."` is unwrapped.
WINDOWS_DENY = (
    (re.compile(r"\bformat\s+[a-zA-Z]:", re.I), "formats a drive"),
    (re.compile(r"\bdiskpart\b", re.I), "partitions disks"),
    (re.compile(r"\bbcdedit\b", re.I), "edits the boot configuration"),
    (re.compile(r"\bvssadmin\b.*\bdelete\b", re.I), "deletes shadow copies"),
    (re.compile(r"\bcipher\s+/w", re.I), "wipes free space irrecoverably"),
    (re.compile(r"\b(del|erase)\b.*[/-][sS].*\b[a-zA-Z]:\\?(\s|$)", re.I),
     "recursive delete of a drive root"),
    (re.compile(r"\brd\b.*[/-][sS].*\b[a-zA-Z]:\\?(\s|$)", re.I),
     "recursive delete of a drive root"),
    (re.compile(r"Remove-Item\b.*-Recurse.*-Force.*[a-zA-Z]:\\?(\s|\"|$)", re.I),
     "recursive force delete of a drive root"),
    (re.compile(r"Set-ExecutionPolicy\b.*\bUnrestricted\b", re.I),
     "disables PowerShell script protection"),
    (re.compile(r"(Invoke-WebRequest|iwr|curl)\b[^|]*\|\s*(iex|Invoke-Expression)", re.I),
     "piping a download into PowerShell"),
    (re.compile(r"\b(shutdown|Stop-Computer|Restart-Computer)\b", re.I),
     "host power control"),
)

WINDOWS_CONFIRM_COMMANDS = {
    "del": "deletes files", "erase": "deletes files",
    "rd": "removes directories", "rmdir": "removes directories",
    "move": "moves files", "ren": "renames files", "rename": "renames files",
    "reg": "edits the registry", "regedit": "edits the registry",
    "sc": "controls Windows services", "net": "changes users or shares",
    "taskkill": "terminates processes", "wmic": "runs system management queries",
    "icacls": "changes permissions", "takeown": "changes ownership",
    "attrib": "changes file attributes", "schtasks": "changes scheduled tasks",
    "powershell": "runs an arbitrary script", "pwsh": "runs an arbitrary script",
    "cmd": "runs an arbitrary command",
}

#: macOS specifics on top of the POSIX set
MACOS_CONFIRM_COMMANDS = {
    "launchctl": "changes launch agents", "diskutil": "changes disks",
    "csrutil": "changes System Integrity Protection",
    "spctl": "changes Gatekeeper", "defaults": "changes system preferences",
    "softwareupdate": "changes installed system software",
}

#: commands that block forever waiting on a terminal
INTERACTIVE = {"vim", "vi", "nano", "emacs", "less", "more", "top", "htop",
               "man", "pico", "joe", "ed", "screen", "tmux"}


#: commands that take another command as an argument. Inspecting only the head
#: of a segment is useless against these - `bash -c "sudo rm -rf /"` has head
#: `bash`. The inner command is extracted and classified recursively.
FLAG_WRAPPERS = {
    "bash": ("-c",), "sh": ("-c",), "zsh": ("-c",), "ksh": ("-c",),
    "dash": ("-c",), "ash": ("-c",), "busybox": ("-c",),
    "powershell": ("-Command", "-c", "-EncodedCommand"),
    "pwsh": ("-Command", "-c"), "cmd": ("/c", "/C", "/k", "/K"),
    "python": ("-c",), "python3": ("-c",), "perl": ("-e",),
    "ruby": ("-e",), "node": ("-e", "--eval"), "php": ("-r",),
}

#: commands that run whatever follows them, after their own options
PREFIX_WRAPPERS = {
    "env", "nohup", "nice", "ionice", "stdbuf", "setsid", "time", "chrt",
    "command", "exec", "eval", "xargs", "watch", "script", "unbuffer",
    "sudo", "doas", "su", "timeout", "flock", "torify", "proxychains",
    # elevation / namespace / tracing wrappers: the command they run must be
    # extracted and classified, or `strace -f sudo id` shields the sudo
    "pkexec", "runuser", "chroot", "unshare", "nsenter", "setarch",
    "strace", "ltrace",
}

#: options of the prefix wrappers that consume a following value
_PREFIX_OPTS_WITH_VALUE = {"-u", "-g", "-s", "-n", "-I", "-i", "--user",
                           "--group", "--signal", "-k", "--kill-after",
                           "-o", "-e", "-p", "-E", "-P"}   # strace/ltrace value opts

#: writes here are refused outright, workspace or not
SYSTEM_WRITE_PATHS = (
    "/etc", "/usr", "/bin", "/sbin", "/boot", "/dev", "/sys", "/proc",
    "/lib", "/lib64", "/var/spool/cron", "/Library/LaunchAgents",
    "/Library/LaunchDaemons", "/System", "C:\\Windows", "C:\\Program Files",
)

#: shell-init and credential files - a classic persistence target
SENSITIVE_SUFFIXES = (
    ".bashrc", ".bash_profile", ".zshrc", ".profile", ".zprofile",
    "authorized_keys", "id_rsa", "id_ed25519", ".npmrc", ".pypirc",
    ".netrc", ".git/config", ".gitconfig", "known_hosts",
)

# `\|?` after the operator handles the `>|` "clobber" redirect: without it the
# target class `[^\s;|&]+` could not begin at the `|`, the whole match failed,
# and `echo x >| /etc/passwd` had no detected write target at all.
_REDIRECT = re.compile(r"(?:\d?>>?|&>)\|?\s*([^\s;|&]+)")


def _expand_user(path: str) -> str:
    try:
        return os.path.expanduser(path)
    except Exception:
        return path


def _write_targets(segment: str, argv: Optional[List[str]]) -> List[str]:
    """
    Every path this segment could write to: redirects, tee, dd of=, and the
    destination of the file-mutating commands.

    The redirect-only version let `touch /etc/x`, `cp secret /outside/proj` and
    `mv x /somewhere` past the write-target check entirely, so an absolute path
    outside the project (which `_judge_write_target` is meant to CONFIRM, and a
    system path to DENY) was only caught for `>`/`tee`/`dd`.
    """
    targets = [m.group(1).strip("\"'") for m in _REDIRECT.finditer(segment)]
    if argv:
        base = os.path.basename(argv[0])
        nonflag = [a for a in argv[1:] if not a.startswith("-")]
        if base == "tee":
            targets += nonflag
        elif base == "dd":
            targets += [a.split("=", 1)[1] for a in argv[1:] if a.startswith("of=")]
        elif base in ("cp", "mv", "install", "rsync") and len(nonflag) >= 2:
            targets.append(nonflag[-1])          # destination is the last operand
        elif base in ("touch", "ln", "mkdir", "truncate", "unlink"):
            targets += nonflag
    # Discard targets that are not real file writes: POSIX /dev/* and the Windows
    # null device `nul`/`NUL` (a `2>nul` redirect is silencing output, not writing
    # a file, and must not be judged as a write in the read-only phase).
    _DISCARD = ("/dev/null", "/dev/stdout", "/dev/stderr", "&1", "&2")
    return [t for t in targets
            if t and t not in _DISCARD and t.lower() not in ("nul", "nul:")]


def _judge_write_target(target: str, workspace: Optional[str]) -> Optional[Tuple[str, str]]:
    """-> (decision, reason) when a write target is not acceptable."""
    t = _expand_user(target)
    # Resolve a RELATIVE target against the workspace before judging it. The
    # bash tool runs with cwd=workspace_root(), so `> ../../../etc/passwd` lands
    # in /etc — but the old code only normalised absolute paths, so relative
    # traversal was never checked against the system-path or outside-project
    # rules and sailed through as ALLOW.
    if os.path.isabs(t):
        norm = os.path.normpath(t)
    elif workspace:
        norm = os.path.normpath(os.path.join(workspace, t))
    else:
        norm = os.path.normpath(os.path.abspath(t))
    low = norm.replace("\\", "/").lower()
    for sysdir in SYSTEM_WRITE_PATHS:
        sd = sysdir.replace("\\", "/").lower()
        if low == sd or low.startswith(sd.rstrip("/") + "/"):
            return DENY, f"writes into a system location ({target})"
    for suffix in SENSITIVE_SUFFIXES:
        if low.endswith(suffix.lower()):
            return DENY, f"writes to a credential or shell-init file ({target})"
    if workspace and not is_within(workspace, norm):
        return CONFIRM, f"writes outside the project directory ({target})"
    return None


def _inner_commands(argv: List[str]) -> List[str]:
    """Commands hidden inside a wrapper invocation."""
    if not argv:
        return []
    base = os.path.basename(argv[0])
    out: List[str] = []

    if base in FLAG_WRAPPERS:
        flags = FLAG_WRAPPERS[base]
        for i, tok in enumerate(argv[1:], start=1):
            if tok in flags and i + 1 < len(argv):
                out.append(argv[i + 1])
        return out

    if base in PREFIX_WRAPPERS:
        rest = argv[1:]
        while rest:
            tok = rest[0]
            if _ENV_ASSIGN.match(tok):
                rest = rest[1:]; continue
            if tok in _PREFIX_OPTS_WITH_VALUE and len(rest) > 1:
                rest = rest[2:]; continue
            if tok.startswith("-"):
                rest = rest[1:]; continue
            if base == "timeout" and re.match(r"^[\d.]+[smhd]?$", tok):
                rest = rest[1:]; continue
            break
        if rest:
            if len(rest) == 1:
                # already a complete command string, e.g. eval "sudo id".
                # Quoting it would produce the opaque token "'sudo id'", whose
                # basename is not `sudo`, and it would sail straight through.
                out.append(rest[0])
            else:
                # multiple tokens: preserve quoting so a nested payload such as
                # env FOO=1 bash -c "git push" survives the round trip intact
                out.append(" ".join(shlex.quote(r) if (" " in r or not r) else r
                                    for r in rest))
        return out

    if base == "find":
        for i, tok in enumerate(argv):
            if tok in ("-exec", "-execdir", "-ok") and i + 1 < len(argv):
                tail = []
                for t in argv[i + 1:]:
                    if t in (";", "+", "\\;"):
                        break
                    tail.append(t)
                if tail:
                    out.append(" ".join(tail))
    return out


@dataclass
class CommandVerdict:
    decision: str                      # ALLOW | CONFIRM | DENY
    reason: str = ""
    segments: List[str] = field(default_factory=list)
    needs_shell: bool = False

    @property
    def allowed(self) -> bool:
        return self.decision == ALLOW


# --------------------------------------------------------------------------- #
# Risk categories, for auto-approval policy.
#
# A CONFIRM verdict is not one thing. "make a directory in the project" and
# "npm publish" are both CONFIRM, and a user who wants to stop being asked about
# the first almost never means the second. A single auto-approve boolean would
# collapse that distinction and quietly delete the value of this whole module,
# so approval policy is expressed over these categories instead.
#
# DENY is never in scope here. Nothing in this file allows a DENY to be
# auto-approved, at any tier — a DENY is not a question.
# --------------------------------------------------------------------------- #

RISK_WORKSPACE = "workspace"     #: effects confined to the project directory
RISK_MACHINE = "machine"         #: affects this computer outside the project
RISK_NETWORK = "network"         #: reaches or publishes to somewhere else
RISK_DESTRUCTIVE = "destructive" #: irreversible data loss

#: Ordered least to most dangerous. A tier auto-approves everything at or below
#: its own level.
RISK_ORDER = [RISK_WORKSPACE, RISK_MACHINE, RISK_NETWORK, RISK_DESTRUCTIVE]

#: reason-fragment -> category. Matched against CommandVerdict.reason, which is
#: written by the tables above, so this stays in sync by construction.
_RISK_BY_REASON = (
    ("irrecoverable delete", RISK_DESTRUCTIVE),
    ("recursive delete", RISK_DESTRUCTIVE),
    ("recursive or forced delete", RISK_DESTRUCTIVE),
    ("deletes files", RISK_DESTRUCTIVE),
    ("removes directories", RISK_DESTRUCTIVE),
    ("formats", RISK_DESTRUCTIVE),
    ("publishes", RISK_NETWORK),
    ("pushes", RISK_NETWORK),
    ("remote host", RISK_NETWORK),
    ("controls containers", RISK_NETWORK),
    ("controls a cluster", RISK_NETWORK),
    ("changes infrastructure", RISK_NETWORK),
    ("can delete at the destination", RISK_NETWORK),
    ("network", RISK_NETWORK),
    ("installs", RISK_NETWORK),
    ("as root", RISK_MACHINE),
    ("switches user", RISK_MACHINE),
    ("system services", RISK_MACHINE),
    ("changes mounts", RISK_MACHINE),
    ("scheduled jobs", RISK_MACHINE),
    ("terminates processes", RISK_MACHINE),
    ("ownership", RISK_MACHINE),
    ("permissions", RISK_MACHINE),
    ("power control", RISK_MACHINE),
    ("system location", RISK_MACHINE),
    ("outside the workspace", RISK_MACHINE),
    ("sensitive", RISK_MACHINE),
)


#: Reason fragments whose danger depends on WHERE they point, not what they do.
#: `rm -rf node_modules` inside a project is routine housekeeping; the identical
#: command aimed at $HOME is not. Verb alone cannot tell them apart.
_TARGET_SENSITIVE = ("recursive or forced delete", "recursive delete",
                     "deletes files", "removes directories",
                     "permissions", "ownership")

#: Never downgraded by location. `shred` overwrites the bytes — "it was only a
#: project file" is no comfort when the file is unrecoverable.
_NEVER_DOWNGRADE = ("irrecoverable",)


def _paths_in(command: str) -> List[str]:
    """Path-looking arguments, for deciding whether an effect stays local."""
    parts = _split_args(command or "") or []
    return [p for p in parts[1:] if p and not p.startswith("-")]


def _all_inside(command: str, workspace: Optional[str]) -> bool:
    """True when every path argument resolves inside the workspace."""
    if not workspace:
        return False
    candidates = _paths_in(command)
    if not candidates:
        return False
    for raw in candidates:
        # `~` and `$VAR` cannot be resolved statically — `~/Documents` naively
        # joined to the workspace looks like `<ws>/~/Documents`, i.e. inside.
        # Anything unresolvable is treated as outside, which fails closed.
        if "~" in raw or "$" in raw or "%" in raw:
            return False
        target = raw if os.path.isabs(raw) else os.path.join(workspace, raw)
        try:
            if not is_within(workspace, target):
                return False
        except Exception:
            return False
    return True


def risk_of(verdict: "CommandVerdict", command: str = "",
            workspace: Optional[str] = None) -> str:
    """
    Categorise a CONFIRM verdict for auto-approval purposes.

    Unrecognised reasons deliberately fall to RISK_MACHINE, not RISK_WORKSPACE:
    an approval policy must never widen itself because a rule was added to the
    tables above and nobody updated this map.
    """
    reason = (verdict.reason or "").lower()
    for fragment, category in _RISK_BY_REASON:
        if fragment in reason:
            # A target-sensitive action confined to the project is workspace
            # risk. This is what makes the "workspace" tier worth having: it
            # covers `rm -rf build`, which users approve dozens of times a day,
            # without covering `sudo`, `git push` or anything outside the repo.
            if (category in (RISK_DESTRUCTIVE, RISK_MACHINE)
                    and not any(t in reason for t in _NEVER_DOWNGRADE)
                    and any(t in reason for t in _TARGET_SENSITIVE)
                    and _all_inside(command, workspace)):
                return RISK_WORKSPACE
            return category
    return RISK_MACHINE


def auto_approves(tier: str, verdict: "CommandVerdict", command: str = "",
                  workspace: Optional[str] = None) -> bool:
    """
    Whether `tier` covers this verdict.

    Tiers: "off" (ask everything), "workspace", "machine", "network", "all".
    A DENY is never covered, whatever the tier says.
    """
    if verdict.decision != CONFIRM:
        return False
    tier = (tier or "off").strip().lower()
    if tier in ("off", "", "none", "false"):
        return False
    category = risk_of(verdict, command, workspace)
    # Floor: irreversible destruction aimed outside the project is never
    # auto-approved, at any tier including "all". Auto-approval exists to stop
    # re-answering the SAME prompt dozens of times; `rm -rf /etc` is not that
    # prompt, and a convenience feature should not be able to end a machine.
    # Anyone who genuinely wants it can still answer the question.
    if category == RISK_DESTRUCTIVE and not _all_inside(command, workspace):
        return False
    if tier in ("all", "everything", "true"):
        return True
    try:
        return RISK_ORDER.index(category) <= RISK_ORDER.index(tier)
    except ValueError:
        return False        # unknown tier name: fail closed


def split_segments(command: str) -> List[str]:
    """Every separately-executed command in a shell line."""
    return [s.strip() for s in _SEGMENT.split(command) if s.strip()]


def _head(segment: str) -> Optional[List[str]]:
    """
    argv of one segment, re-anchored on the real command.

    Drops, from the front: `VAR=value` assignments, and shell reserved
    words / grouping tokens (`{`, `if`, `for`, `do`, ...). The latter is the
    C-1 fix — without it a segment like `{ sudo rm -rf /` was judged on `{`.

    Returns:
      * None  -> the segment could not be tokenised (caller escalates to CONFIRM)
      * []    -> the segment was pure keywords/grouping (`}`, `done`, `fi`);
                 there is no command to run, so the caller skips it
      * argv  -> the real command and its arguments
    """
    parts = _split_args(segment)
    if parts is None:
        return None
    changed = True
    while parts and changed:
        changed = False
        tok = parts[0]
        if _ENV_ASSIGN.match(tok):
            parts = parts[1:]; changed = True; continue
        if tok in _SHELL_KEYWORDS:
            parts = parts[1:]; changed = True; continue
        # a grouping char glued to the command, e.g. `(sudo` or `{ls`
        if len(tok) > 1 and tok[0] in _LEADING_GROUP_CHARS:
            stripped = tok.lstrip(_LEADING_GROUP_CHARS)
            if stripped:
                parts = [stripped] + parts[1:]; changed = True; continue
    return parts


def _is_root_target(arg: str) -> bool:
    """
    True when `arg` names the filesystem root or a direct glob of it.

    Used to turn `rm -rf /`, `rm -rf /*`, `rm -fr /home/../`, `rm -rf ~` and the
    Windows drive-root forms into a hard DENY regardless of flag arrangement.
    """
    raw = (arg or "").strip().strip("\"'")
    if not raw:
        return False
    # Deleting the whole home directory is as catastrophic as deleting root and
    # never a legitimate agent action, so `~`, `~/`, `$HOME`, `${HOME}` and the
    # resolved home path are all root targets (this is what the docstring
    # promises; the old code let `rm -rf ~` through as a mere CONFIRM).
    if raw in ("~", "~/", "$HOME", "${HOME}", "$HOME/", "${HOME}/"):
        return True
    a = _expand_user(raw)
    try:
        home = os.path.expanduser("~")
        if home and os.path.normpath(a) == os.path.normpath(home):
            return True
    except Exception:
        pass
    # normalise separators but keep it a string test — the target need not exist
    low = a.replace("\\", "/")
    if low in ("/", "/*", "/.", "/..", "/*/", "//"):
        return True
    # a Windows drive root: C:\  C:/  C:\*  C:
    if re.match(r"^[A-Za-z]:[\\/]?\*?$", a):
        return True
    # resolve traversal like /home/../ -> /
    try:
        if os.path.isabs(a):
            norm = os.path.normpath(a).replace("\\", "/")
            if norm in ("/", "\\") or re.match(r"^[A-Za-z]:/?$", norm):
                return True
            # a glob that sweeps the whole root: /*  or  C:/*
            if re.match(r"^(/|[A-Za-z]:/)\*$", norm + ("/*" if a.endswith("*") and not norm.endswith("*") else "")):
                return True
    except Exception:
        pass
    return False


#: POSIX shell interpreters. Invoked WITHOUT `-c` they read commands from
#: stdin, a herestring, or a script file — arbitrary execution we cannot see,
#: so `cat payload | sh`, `sh <<<"sudo id"` and `sh script.sh` escalate.
SHELL_INTERPRETERS = {"sh", "bash", "zsh", "ksh", "dash", "ash", "busybox", "fish"}

#: commands whose whole job is to power the host down — never an agent action.
#: Judged on the resolved command name, NOT a raw-text regex, so that
#: `grep -rn shutdown .` and `git log --grep=halt` are ordinary searches.
POWER_COMMANDS = {"shutdown", "reboot", "halt", "poweroff", "init", "telinit"}

#: git global options that sit BEFORE the subcommand; some consume a value.
_GIT_GLOBAL_VALUE_OPTS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace",
                         "--exec-path", "--super-prefix"}


def _looks_compound(argv: List[str]) -> bool:
    """
    True when a segment is a compound-shell construct we cannot reduce to one
    command — a function definition, a `case` arm, a subshell.

    `_head` only strips reserved words from the FRONT, so `f() { sudo id; }`
    left `f()` as the head and `case x in x)` left `x`, both judged benign while
    the real `sudo`/`rm` rode along as arguments or in a sibling segment. Tokens
    are inspected post-tokenisation, so parens inside a QUOTED argument
    (`python -c "print(1)"`, `echo "(a)"`) are one token and do not trip this.
    """
    for t in argv:
        if t in ("{", "}", "(", ")"):
            return True
        if re.fullmatch(r"[\w.\-]+\(\)", t):        # function definition: f()
            return True
        if t.endswith(")") and "(" not in t:        # unmatched close: case arm / subshell
            return True
    return False


def _git_subcommand(argv: List[str]) -> Optional[str]:
    """
    The real git subcommand, skipping global options.

    `git -c core.pager=cat push` has argv[1] == `-c`, so keying the danger
    tables on argv[1] missed the `push`. Global options (`-c`, `-C`, `-p`,
    `--git-dir`, ...) are skipped, honouring the ones that consume a value.
    """
    i = 1
    while i < len(argv):
        tok = argv[i]
        if not tok.startswith("-"):
            return tok
        if "=" in tok:                              # --git-dir=/x : value attached
            i += 1; continue
        if tok in _GIT_GLOBAL_VALUE_OPTS:           # -c core.x=y : value is next token
            i += 2; continue
        i += 1                                      # a valueless flag like -p
    return None


def classify_command(command: str, allow_network: bool = True,
                     workspace: Optional[str] = None, read_only: bool = False,
                     _depth: int = 0) -> CommandVerdict:
    """
    Judge a whole shell line. The strictest verdict across all segments wins.

    Three things make this more than a blocklist:

    * every segment of a pipeline or `;` chain is inspected, not just the first
    * wrapper commands are UNWRAPPED and their payload classified recursively -
      without this, `bash -c "sudo rm -rf /"` reads as a harmless `bash`
    * write targets are checked, so `echo x > /etc/passwd` is not judged on
      `echo`

    Anything unparseable, or hidden inside `$(...)`, escalates to CONFIRM
    rather than being waved through.
    """
    command = (command or "").strip()
    if not command:
        return CommandVerdict(DENY, "empty command")
    if _depth > 3:
        return CommandVerdict(CONFIRM, "command nesting too deep to analyse")

    for pattern, why in DENY_PATTERNS:
        if pattern.search(command):
            return CommandVerdict(DENY, f"blocked: {why}")
    if IS_WINDOWS:
        for pattern, why in WINDOWS_DENY:
            if pattern.search(command):
                return CommandVerdict(DENY, f"blocked: {why}")

    segments = split_segments(command)
    needs_shell = bool(_SEGMENT.search(command)) or bool(_SUBSTITUTION.search(command)) \
        or any(c in command for c in "><*?~")

    verdict = CommandVerdict(ALLOW, "", segments, needs_shell)

    def escalate(decision: str, reason: str):
        if decision == DENY:
            verdict.decision, verdict.reason = DENY, reason
        elif decision == CONFIRM and verdict.decision != DENY:
            verdict.decision, verdict.reason = CONFIRM, reason

    if _SUBSTITUTION.search(command):
        escalate(CONFIRM, "contains command substitution, which cannot be checked statically")

    for seg in segments:
        argv = _head(seg)
        if argv is None:
            return CommandVerdict(CONFIRM, "command could not be parsed safely",
                                  segments, needs_shell)
        if not argv:
            # pure grouping/keywords (`}`, `done`, `fi`): nothing executes here
            continue
        base = os.path.basename(argv[0])
        # The effective subcommand for the danger tables. For git this skips
        # global options (`git -c x=y push` -> `push`); otherwise it is argv[1].
        sub = (_git_subcommand(argv) if base == "git"
               else (argv[1] if len(argv) > 1 else None))

        # A punctuation-leading head that survived keyword stripping is a
        # construct we do not model. Default such a segment to CONFIRM rather
        # than letting it fall through to ALLOW — the safe direction for the
        # unknown. (Ordinary commands — ls, ./build.sh, path/to/tool — start
        # with an alphanumeric or a path character and are unaffected.)
        if not base or not (base[0].isalnum() or base[0] in "._-+/\\@"):
            escalate(CONFIRM, f"unrecognised command form ({base!r})")

        # A compound construct (`f() { … }`, `case … )`, a subshell) that
        # keyword-stripping could not reduce: the head we are judging is a
        # fragment, so never fall through to ALLOW on it.
        if _looks_compound(argv):
            escalate(CONFIRM, "compound shell construct that cannot be "
                              "statically reduced to a single command")

        # A bare shell interpreter with no `-c` reads its program from stdin,
        # a herestring, or a file — `cat payload | sh`, `sh <<<"sudo id"`.
        if base in SHELL_INTERPRETERS:
            has_script_flag = any(a in FLAG_WRAPPERS.get(base, ()) for a in argv[1:])
            if not has_script_flag:
                escalate(CONFIRM, f"`{base}` runs commands read from stdin or a script")

        # Power control, judged on the resolved name (not raw text).
        if base in POWER_COMMANDS:
            return CommandVerdict(DENY, f"blocked: `{base}` powers off the host",
                                  segments, needs_shell)

        # --- read-only phase: nothing may change on disk ---
        if read_only:
            if base in MUTATING_COMMANDS:
                return CommandVerdict(
                    DENY, f"`{base}` modifies files, and this is a read-only "
                          f"phase - make changes in the execution phase",
                    segments, needs_shell)
            if sub is not None and (base, sub) in MUTATING_SUBCOMMANDS:
                return CommandVerdict(
                    DENY, f"`{base} {sub}` modifies state, and this is a "
                          f"read-only phase", segments, needs_shell)
            if base == "sed" and any(a.startswith("-i") for a in argv[1:]):
                return CommandVerdict(DENY, "`sed -i` edits in place, and this "
                                            "is a read-only phase",
                                      segments, needs_shell)
            wt = _write_targets(seg, argv)
            if wt:
                return CommandVerdict(
                    DENY, f"writes to {wt[0]}, and this is a read-only phase",
                    segments, needs_shell)

        # --- where could this segment write? ---
        for target in _write_targets(seg, argv):
            judged = _judge_write_target(target, workspace)
            if judged:
                d, why = judged
                if d == DENY:
                    return CommandVerdict(DENY, f"blocked: {why}", segments, needs_shell)
                escalate(d, why)

        # --- does it carry another command? ---
        for inner in _inner_commands(argv):
            inner_verdict = classify_command(inner, allow_network, workspace,
                                             read_only, _depth + 1)
            if inner_verdict.decision == DENY:
                return CommandVerdict(
                    DENY, f"{inner_verdict.reason} (inside `{base}`)",
                    segments, needs_shell)
            if inner_verdict.decision == CONFIRM:
                escalate(CONFIRM, f"{inner_verdict.reason} (inside `{base}`)")

        if base in INTERACTIVE:
            return CommandVerdict(DENY,
                                  f"`{base}` is interactive and would hang; "
                                  f"use a non-interactive flag",
                                  segments, needs_shell)
        if base == "git" and sub == "commit":
            # DENY only when the commit would actually block on an editor.
            # `-m`, `--message`, `-F/--file`, `-C/--reuse-message`,
            # `-c/--reedit-message` and `--no-edit` all supply a message; the
            # old check accepted only literal `-m` and wrongly refused the rest.
            _msg_flags = ("-m", "--message", "-F", "--file", "-C",
                          "--reuse-message", "-c", "--reedit-message", "--no-edit")
            has_message = any(a == f or (f.startswith("--") and a.startswith(f + "="))
                              for a in argv[2:] for f in _msg_flags)
            if not has_message:
                return CommandVerdict(
                    DENY, "git commit without a message opens an editor and hangs",
                    segments, needs_shell)

        platform_confirm = {}
        if IS_WINDOWS:
            platform_confirm = WINDOWS_CONFIRM_COMMANDS
        elif IS_MACOS:
            platform_confirm = MACOS_CONFIRM_COMMANDS
        base_noext = base[:-4] if base.lower().endswith(".exe") else base
        if base_noext.lower() in platform_confirm:
            escalate(CONFIRM, f"`{base}` {platform_confirm[base_noext.lower()]}")
            continue
        if base in CONFIRM_COMMANDS:
            escalate(CONFIRM, f"`{base}` {CONFIRM_COMMANDS[base]}")
            continue
        if sub is not None and (base, sub) in CONFIRM_SUBCOMMANDS:
            escalate(CONFIRM, f"`{base} {sub}` {CONFIRM_SUBCOMMANDS[(base, sub)]}")
            continue
        if base == "rm":
            flags = [a for a in argv[1:] if a.startswith("-") and not a == "--"]
            recursive = any(("r" in f or "R" in f) for f in flags)
            force = any("f" in f for f in flags)
            targets = [a for a in argv[1:] if not a.startswith("-")]
            # recursive + force at a root path is catastrophic and never
            # legitimate — DENY regardless of how the flags were written
            # (`-rf`, `-fr`, `-r -f`) or what follows the slash (`/`, `/*`, `/;`).
            if recursive and force and any(_is_root_target(t) for t in targets):
                return CommandVerdict(
                    DENY, "recursive force delete of a filesystem root",
                    segments, needs_shell)
            if recursive or force:
                escalate(CONFIRM, "recursive or forced delete")
                continue
        if not allow_network and base in {"curl", "wget", "nc", "ncat", "telnet"}:
            return CommandVerdict(DENY, f"network access is disabled (`{base}`)",
                                  segments, needs_shell)

    return verdict


# --------------------------------------------------------------------------- #
# Path sandbox
# --------------------------------------------------------------------------- #

class PathNotAllowed(Exception):
    pass


def _real(p) -> Path:
    return Path(os.path.realpath(os.path.abspath(str(p))))


def is_within(root, candidate) -> bool:
    """True when `candidate` resolves inside `root`. Symlink-aware."""
    try:
        r, c = _real(root), _real(candidate)
        return os.path.commonpath([str(r), str(c)]) == str(r)
    except (ValueError, OSError):
        return False


def safe_join(root, user_path: str) -> Path:
    """
    Resolve a user/model supplied path inside `root`.

    Absolute inputs are rejected.  Callers that intentionally accept an
    absolute project path must validate it separately with ``is_within``.
    Raises PathNotAllowed if the result lands outside, including via symlinks.
    """
    raw = str(user_path or "")
    # Never let a platform-specific absolute form become a relative-looking
    # string.  In particular ``C:/...`` is not absolute on POSIX (tests and
    # servers may run there) but is absolute once the same project is opened on
    # Windows.  Reject it consistently instead of depending on Path joining
    # rules of the host that happens to validate it.
    if (os.path.isabs(raw) or raw.startswith("\\\\")
            or re.match(r"^[A-Za-z]:[\\/]", raw)):
        raise PathNotAllowed(f"absolute path is not allowed: {user_path!r}")
    rel = raw.replace("\\", "/").lstrip("/")
    target = _real(Path(root) / rel)
    if not is_within(root, target):
        raise PathNotAllowed(f"path escapes the project directory: {user_path!r}")
    return target


class PathSandbox:
    """Roots a set of allowed directories and validates every access."""

    def __init__(self, roots: Iterable[str]):
        self.roots = [_real(r) for r in roots if r]

    def check(self, path) -> Path:
        p = _real(path)
        for r in self.roots:
            if is_within(r, p):
                return p
        raise PathNotAllowed(f"{path!r} is outside every allowed project directory")

    def add_root(self, root):
        r = _real(root)
        if r not in self.roots:
            self.roots.append(r)


# --------------------------------------------------------------------------- #
# Local server auth
# --------------------------------------------------------------------------- #

TOKEN_ENV = "AEVE_API_TOKEN"
TOKEN_HEADER = "X-Aeve-Token"


def _chmod_600(path: Path):
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass          # Windows and some filesystems do not support this


def get_or_create_token(app_dir) -> str:
    """
    Session token for the local API. Generated once, stored 0600.

    Binding to 127.0.0.1 is not access control: every other process and
    container on the machine can reach a loopback port. The token is what
    stops them driving an agent that has shell access.
    """
    env = os.environ.get(TOKEN_ENV)
    if env:
        return env
    app_dir = Path(app_dir)
    app_dir.mkdir(parents=True, exist_ok=True)
    path = app_dir / "api_token"
    if path.exists():
        stored = path.read_text(encoding="utf-8").strip()
        tok = stored
        try:
            import secretstore
            tok = secretstore.decrypt(stored)       # plaintext passes through
            # migrate a legacy plaintext token file to encrypted at rest
            if tok and stored == tok and secretstore.protects_at_rest():
                enc = secretstore.encrypt(tok)
                if enc != tok:
                    _tmp = path.with_suffix(".tmp")
                    _tmp.write_text(enc, encoding="utf-8")
                    _chmod_600(_tmp)
                    os.replace(_tmp, path)
                    _chmod_600(path)
        except Exception:
            tok = stored
        if tok:
            os.environ[TOKEN_ENV] = tok
            return tok
        # undecryptable (copied from another user/machine): mint a fresh one
        try:
            path.unlink()
        except OSError:
            pass
    tok = secrets.token_urlsafe(32)
    # Create with 0600 ATOMICALLY (O_CREAT|O_EXCL|mode), not write-then-chmod:
    # the old order left a window where the token file was world-readable, so a
    # local watcher could win the race and read the secret before the chmod.
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        # created concurrently between the exists() check and here — use the
        # winner's token rather than clobbering it
        existing = path.read_text(encoding="utf-8").strip()
        try:
            import secretstore
            existing = secretstore.decrypt(existing)
        except Exception:
            pass
        if existing:
            os.environ[TOKEN_ENV] = existing
            return existing
        fd = os.open(str(path), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    stored_tok = tok
    try:
        import secretstore
        stored_tok = secretstore.encrypt(tok)       # at-rest encryption
    except Exception:
        pass
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(stored_tok)
    _chmod_600(path)          # belt-and-suspenders where the open mode is ignored
    os.environ[TOKEN_ENV] = tok
    return tok


def token_matches(expected: str, presented: Optional[str]) -> bool:
    """Constant-time compare; never `==` on a secret."""
    if not expected or not presented:
        return False
    # compare_digest raises TypeError on a non-ASCII str, so a stray high byte
    # in the header would 500 instead of cleanly failing auth. Compare bytes.
    try:
        return hmac.compare_digest(str(expected).encode("utf-8"),
                                   str(presented).encode("utf-8"))
    except (TypeError, ValueError):
        return False


def origin_allowed(origin: Optional[str]) -> bool:
    """
    Reject cross-site requests. A browser on any page can POST to localhost;
    without this a visited web page could drive the agent.
    """
    if not origin:
        return True                      # non-browser client
    # \Z, not $: `$` also matches just before a trailing newline, so a
    # malformed "http://localhost\n" would pass. \Z anchors to the true end,
    # and we do NOT strip — a well-formed Origin header carries no whitespace,
    # so anything that needs cleaning is already suspect and stays rejected.
    return bool(re.match(r"^https?://(127\.0\.0\.1|localhost)(:\d+)?\Z", origin))


# --------------------------------------------------------------------------- #
# Secrets
# --------------------------------------------------------------------------- #

SECRET_KEY_HINTS = ("key", "token", "secret", "password", "passwd", "credential")

# Vendor API-key formats — distinctive prefixes, safe to redact anywhere.
_SECRET_VALUE = re.compile(
    r"\b(sk-[A-Za-z0-9_\-]{16,}|sk_live_[A-Za-z0-9]{16,}|sk_test_[A-Za-z0-9]{16,}"
    r"|rk_live_[A-Za-z0-9]{16,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|AIza[0-9A-Za-z_\-]{30,}"
    r"|xox[baprs]-[A-Za-z0-9\-]{10,}|AKIA[0-9A-Z]{16}"
    r"|glpat-[A-Za-z0-9_\-]{20,}|dop_v1_[A-Za-z0-9]{32,}"
    r"|npm_[A-Za-z0-9]{30,}|hf_[A-Za-z0-9]{30,}"
    r"|AQ\.[A-Za-z0-9_\-]{20,})\b")

# PEM / OpenSSH / PGP private-key and PGP-message blocks. This is the gap the
# audit called out: `cat id_rsa`, a .pem, or a stack trace echoing key material
# sent the whole body through unredacted, matching no vendor prefix. The
# `(?: BLOCK)?` also catches `-----BEGIN PGP PRIVATE KEY BLOCK-----`.
_PEM_BLOCK = re.compile(
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY(?: BLOCK)?-----.*?"
    r"-----END (?:[A-Z0-9 ]+ )?PRIVATE KEY(?: BLOCK)?-----"
    r"|-----BEGIN PGP MESSAGE-----.*?-----END PGP MESSAGE-----",
    re.DOTALL)

# JSON Web Tokens — three base64url segments, the middle one starting `eyJ`.
_JWT = re.compile(
    r"\beyJ[A-Za-z0-9_\-]{6,}\.eyJ[A-Za-z0-9_\-]{6,}\.[A-Za-z0-9_\-]{6,}\b")

# Credentials embedded in a connection URL: scheme://user:PASSWORD@host.
_DB_URL = re.compile(
    r"\b([a-zA-Z][a-zA-Z0-9+.\-]*://[^:/@\s]+:)([^@/\s]+)(@)")

# `Authorization: Bearer <token>` / bare `Bearer <token>`, and `… Basic <b64>`.
_BEARER = re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._\-]{10,}")
_BASIC = re.compile(r"(?i)\b(authorization\s*[:=]\s*basic\s+)[A-Za-z0-9+/=]{8,}")

# AWS secret access keys are a plain 40-char base64 string — too generic to
# redact on shape alone, so only in an explicit assignment context.
_AWS_SECRET = re.compile(
    r"(?i)(aws_secret_access_key\b\s*[=:]\s*['\"]?)([A-Za-z0-9/+]{40,})")

# `password = "..."`, `"api_key": "..."`, `client_secret=...` and friends.
#
# Two things the previous version missed (both verified): a JSON-shaped
# credential (`{"api_key": "..."}`) never matched because a closing quote sits
# between the hint word and the `:`; and a quoted passphrase CONTAINING A SPACE
# was cut at the first space because the value class stopped at whitespace.
# Now: an optional closing quote is allowed before the separator, and the value
# is either a quoted string (spaces and all) or an unquoted run that excludes
# brackets/parens so ordinary code like `token = get_next()` is left alone.
_ASSIGN_SECRET = re.compile(
    r"(?i)(\b(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|"
    r"client[_-]?secret|auth[_-]?token|private[_-]?key|session[_-]?key|"
    r"secret[_-]?key)\b['\"]?\s*[=:]\s*)"
    r"('[^']{4,}'|\"[^\"]{4,}\"|[^\s'\"(){}\[\]<>]{6,})")


def redact(text: str, extra: Iterable[str] = ()) -> str:
    """
    Scrub secrets from anything heading for a log, the UI, or a model prompt.

    Tool output routinely contains `env` dumps, `.env` files, key material and
    stack traces. Redaction errs on the aggressive side on purpose: a value
    wrongly masked in a log is a cosmetic loss, a key that reaches disk or a
    provider is not recoverable.
    """
    if not text:
        return text
    out = _PEM_BLOCK.sub("[redacted private key]", text)
    out = _JWT.sub("[redacted]", out)
    out = _DB_URL.sub(r"\1[redacted]\3", out)
    out = _BEARER.sub(r"\1[redacted]", out)
    out = _BASIC.sub(r"\1[redacted]", out)
    out = _AWS_SECRET.sub(r"\1[redacted]", out)
    out = _ASSIGN_SECRET.sub(r"\1[redacted]", out)
    out = _SECRET_VALUE.sub("[redacted]", out)
    for val in extra:
        if val and len(val) >= 8:
            out = out.replace(val, "[redacted]")
    for k, v in os.environ.items():
        if len(v) >= 12 and any(h in k.lower() for h in SECRET_KEY_HINTS):
            out = out.replace(v, "[redacted]")
    return out


def redact_obj(obj, extra: Iterable[str] = ()):
    """
    redact() applied to every string inside a nested structure, returning a
    NEW structure — the caller's object is never mutated (the executor still
    hands the raw args to the tool; only the copy bound for a log is scrubbed).
    """
    if isinstance(obj, str):
        return redact(obj, extra)
    if isinstance(obj, dict):
        return {k: redact_obj(v, extra) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return type(obj)(redact_obj(v, extra) for v in obj)
    return obj


def secrets_path(app_dir) -> Path:
    """
    API keys belong in the per-user app data directory, not next to the source.
    The install directory is world-readable, often inside a git checkout, and
    read-only in a packaged app.
    """
    p = Path(app_dir) / "secrets.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def write_secrets(app_dir, data: dict) -> Path:
    import json, tempfile
    path = secrets_path(app_dir)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent))
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)
    _chmod_600(path)
    return path


def read_secrets(app_dir) -> dict:
    import json
    path = secrets_path(app_dir)
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
