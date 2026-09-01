#!/usr/bin/env python3
"""
Repo cleanup for Aeve.

Nothing is deleted. Everything classified as junk is MOVED into `_to_delete/`,
grouped by category, so you can look through it and either restore something or
remove the folder yourself.

    python cleanup_repo.py            # dry run - prints the plan, changes nothing
    python cleanup_repo.py --apply    # perform the moves
    python cleanup_repo.py --restore  # put everything in _to_delete/ back

Before moving anything the script greps the files it is KEEPING for references
to each candidate. Anything still referenced is left alone and reported, so a
fixture some test actually depends on does not vanish.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TRASH = ROOT / "_to_delete"

# --------------------------------------------------------------------------- #
# What the project actually is
# --------------------------------------------------------------------------- #

KEEP_DIRS = {
    "aeve_anchor", "aeve_graph", "memory", "thinking", "static", "tests",
    "bench_repos",           # benchmark corpora - kept, but gitignored
    ".git", ".venv",
}

KEEP_FILES = {
    # application
    "core.py", "config.py", "bootstrap.py", "ui_types.py", "aeve_api.py",
    "aeve_server.py", "aeve_desktop.py", "security.py", "aeve_rules.py",
    # CLIs
    "aeve_edit_cli.py", "aeve_read_cli.py", "tool_cli.py",
    # benchmarks (reproduce every published number)
    "bench_appliers.py", "bench_find.py", "bench_journal.py", "bench_memory.py",
    "compare_tokens.py", "crossover.py", "verify_session.py",
    "eval_resolver.py", "validate_queries.py",
    # project metadata
    "README.md", "BENCHMARK_RESULTS.md", "pyproject.toml", "requirements.txt",
    "settings.json", "mcp_config.json", ".gitignore", "AEVE_RULES.md",
    "cleanup_repo.py",
}

# --------------------------------------------------------------------------- #
# What is junk, and why
# --------------------------------------------------------------------------- #

CATEGORIES = {
    "fixtures": (
        "large files copied in as test material - roughly 2 MB of someone "
        "else's source that has no business in this repo",
        ["ceval.c", "cpython_ceval.c", "cpython_main_ceval.c", "frame.py",
         "massive_file.py", "massive_identical_target.py", "identical_target.py",
         "connectionpool.py", "new_http.py", "test.js", "repomap.txt",
         "stress_target.py", "stress_target_BACKUP.py", "parse_http_date.txt"],
    ),
    "scratch_scripts": (
        "one-off scripts from debugging sessions",
        ["run.py", "run_direct.py", "run_edit.py", "run_read.py",
         "run_repomap.py", "run_wrapper.py", "run_aeve.py", "read_test.py",
         "read_test2.py", "test.py", "test_strptime.py", "test_context.py",
         "dummy_test.py", "find_uuid.py", "fix_http.py", "reproduce.py",
         "patch.py", "patch_script.py", "prof.py", "benchmark_parse.py",
         "complex_pipeline.py", "stress_concurrent.py", "stress_identical.py",
         "stress_same_function.py"],
    ),
    "misleading_benchmarks": (
        "artefacts that document claims the code does not support - keep them "
        "out of the repo so nobody cites them again. run_swebench_agent.py does "
        "not use Aeve at all (raw google.generativeai, edits with sed), and "
        "stress_test_log.md records three lost updates as a PASS",
        ["run_swebench_agent.py", "benchmark_task.txt", "temp_prompt.txt",
         "benchmark_container.txt", "benchmark_done.txt", "stress_test_log.md"],
    ),
    "scratch_data": (
        "payloads and intermediate files from manual tool runs",
        ["payload.json", "payload_edit.json", "payload_read.json",
         "payload_stupid.json", "new_code.txt", "new_code_test.txt",
         "patch.txt", "last_known.txt", "test_memory_verify.db"],
    ),
    "caches": (
        "build and tool caches - regenerated automatically, should never have "
        "been committed",
        ["__pycache__", ".pytest_cache", ".aider.tags.cache.v4", "aeve.egg-info"],
    ),
}

GITIGNORE_BLOCK = """
# --- Aeve: build and tool caches ---
__pycache__/
*.py[cod]
*.egg-info/
.pytest_cache/
.aider*
.venv/
venv/

# --- local state, never commit ---
settings.json
secrets.json
AEVE_RULES.md
*.db
*.faiss
*.faiss.ids
server_port
api_token

# --- benchmark corpora (cloned, not ours) ---
bench_repos/

# --- cleanup staging ---
_to_delete/
"""


def referenced_by_kept(name: str) -> list[str]:
    """Which kept files mention this name? Used to veto a move."""
    stem = Path(name).stem
    if len(stem) < 4:
        return []
    pat = re.compile(re.escape(stem))
    hits = []
    targets = [ROOT / f for f in KEEP_FILES if (ROOT / f).is_file()]
    for d in ("aeve_anchor", "aeve_graph", "memory", "thinking", "tests"):
        targets += list((ROOT / d).glob("*.py"))
    for t in targets:
        if t.name == name or t.name == "cleanup_repo.py":
            continue
        try:
            if pat.search(t.read_text(encoding="utf-8", errors="replace")):
                hits.append(str(t.relative_to(ROOT)))
        except OSError:
            continue
    return hits


def human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f}{unit}"
        n /= 1024
    return f"{n:.1f}TB"


def size_of(p: Path) -> int:
    if p.is_file():
        return p.stat().st_size
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


def plan():
    moves, vetoed, total = [], [], 0
    for cat, (why, names) in CATEGORIES.items():
        for name in names:
            src = ROOT / name
            if not src.exists():
                continue
            if cat != "caches":
                refs = referenced_by_kept(name)
                if refs:
                    vetoed.append((name, refs))
                    continue
            sz = size_of(src)
            total += sz
            moves.append((cat, name, sz))
    return moves, vetoed, total


def unexpected():
    """Anything at the top level this script has no opinion about."""
    known = set(KEEP_FILES) | set(KEEP_DIRS) | {"_to_delete"}
    for _, names in ((c, v[1]) for c, v in CATEGORIES.items()):
        known |= set(names)
    return sorted(p.name for p in ROOT.iterdir() if p.name not in known)


def do_apply(moves):
    TRASH.mkdir(exist_ok=True)
    (TRASH / "README.txt").write_text(
        "Moved here by cleanup_repo.py. Nothing was deleted.\n"
        "Run `python cleanup_repo.py --restore` to put it all back,\n"
        "or delete this folder once you are happy.\n", encoding="utf-8")
    for cat, name, _ in moves:
        dest_dir = TRASH / cat
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / name
        if dest.exists():
            dest = dest_dir / f"{name}.dup"
        shutil.move(str(ROOT / name), str(dest))
    print(f"\nMoved {len(moves)} item(s) into {TRASH}")


def do_restore():
    if not TRASH.exists():
        print("Nothing to restore."); return
    n = 0
    for cat_dir in TRASH.iterdir():
        if not cat_dir.is_dir():
            continue
        for item in cat_dir.iterdir():
            shutil.move(str(item), str(ROOT / item.name))
            n += 1
    shutil.rmtree(TRASH, ignore_errors=True)
    print(f"Restored {n} item(s).")


def update_gitignore(apply: bool):
    gi = ROOT / ".gitignore"
    current = gi.read_text(encoding="utf-8") if gi.exists() else ""
    missing = [ln for ln in GITIGNORE_BLOCK.strip().split("\n")
               if ln and not ln.startswith("#") and ln not in current]
    if not missing:
        print("\n.gitignore already covers everything.")
        return
    print(f"\n.gitignore: {len(missing)} rule(s) to add — {', '.join(missing[:6])}"
          + (" ..." if len(missing) > 6 else ""))
    if apply:
        gi.write_text(current.rstrip("\n") + "\n" + GITIGNORE_BLOCK, encoding="utf-8")
        print("  .gitignore updated.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="perform the moves")
    ap.add_argument("--restore", action="store_true", help="undo a previous run")
    args = ap.parse_args()

    if args.restore:
        do_restore(); return

    moves, vetoed, total = plan()
    if not moves:
        print("Nothing to clean.")
    else:
        print(f"{'':2}{'category':<22}{'file':<36}{'size':>8}")
        print("-" * 70)
        last = None
        for cat, name, sz in sorted(moves):
            print(f"  {cat if cat != last else '':<22}{name:<36}{human(sz):>8}")
            last = cat
        print("-" * 70)
        print(f"  {'':22}{len(moves)} items{'':<27}{human(total):>8}")

    if vetoed:
        print("\nKept because something still references them:")
        for name, refs in vetoed:
            print(f"  {name:<34} <- {', '.join(refs[:3])}")

    extra = unexpected()
    if extra:
        print("\nNot classified (left alone, decide yourself):")
        for e in extra:
            print(f"  {e}")

    update_gitignore(args.apply)

    if args.apply:
        do_apply(moves)
        print("\nCheck _to_delete/, then remove it when you are happy.")
    else:
        print("\nDry run. Nothing changed. Re-run with --apply to move these.")


if __name__ == "__main__":
    main()
