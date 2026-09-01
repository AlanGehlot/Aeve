import os
import asyncio
import subprocess

def _git(args, cwd, timeout=10):
    return subprocess.run(["git"] + args, capture_output=True, text=True,
                          cwd=cwd, timeout=timeout,
                          encoding="utf-8", errors="replace")


def _is_internal_path(rel: str) -> bool:
    """Aeve's own bookkeeping (.aeve/conversations.json etc.) must never show
    up in the user's review pane."""
    rel = rel.replace("\\", "/")
    while rel.startswith("./"):
        rel = rel[2:]
    return rel == ".aeve" or rel.startswith(".aeve/") or "/.aeve/" in rel


def _collect_changes_sync(root: str) -> dict:
    """Working-tree changes vs HEAD, plus untracked files. Non-git projects
    (or missing git) degrade to an empty change set instead of erroring."""
    files, total_add, total_del = [], 0, 0
    try:
        diff = _git(["diff", "HEAD", "--numstat"], root)
        if diff.returncode == 0:
            for line in diff.stdout.splitlines():
                parts = line.split("\t")
                if len(parts) < 3:
                    continue
                if _is_internal_path(parts[2]):
                    continue
                a = int(parts[0]) if parts[0].isdigit() else 0
                d = int(parts[1]) if parts[1].isdigit() else 0
                files.append({"path": parts[2], "added": a, "removed": d,
                              "status": "modified"})
                total_add += a; total_del += d
        untracked = _git(["ls-files", "--others", "--exclude-standard"], root)
        if untracked.returncode == 0:
            scanned = 0
            for rel in untracked.stdout.splitlines():
                rel = rel.strip()
                if not rel or _is_internal_path(rel):
                    continue
                scanned += 1
                if scanned > 200:
                    break                    # keep huge repos fast
                full = os.path.join(root, rel)
                lines = 0
                try:
                    if os.path.getsize(full) <= 512 * 1024:
                        with open(full, "r", encoding="utf-8", errors="replace") as f:
                            lines = sum(1 for _ in f)
                except OSError:
                    pass
                files.append({"path": rel, "added": lines, "removed": 0,
                              "status": "new"})
                total_add += lines
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return {"files": [], "added": 0, "removed": 0}
    files.sort(key=lambda f: (-(f["added"] + f["removed"]), f["path"]))
    return {"files": files, "added": total_add, "removed": total_del}


async def _collect_changes(root: str) -> dict:
    return await asyncio.to_thread(_collect_changes_sync, root)


def _file_diff_sync(root: str, rel: str) -> str:
    """Unified diff for one file; untracked files render as pure additions."""
    try:
        r = _git(["diff", "HEAD", "--", rel], root)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout
        full = os.path.join(root, rel)
        if os.path.isfile(full) and os.path.getsize(full) <= 512 * 1024:
            with open(full, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
            body = "".join(f"+{l}\n" for l in content.splitlines())
            n = content.count("\n") + (0 if content.endswith("\n") or not content else 1)
            return (f"diff --git a/{rel} b/{rel}\nnew file\n--- /dev/null\n"
                    f"+++ b/{rel}\n@@ -0,0 +{1},{max(n,1)} @@\n{body}")
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""
