"""
Map-reduce REVIEW -- the same single-shot fan-out the builder uses, applied to
analysis instead of writing.

A "review the project" request used to fall into the general ReAct research
agent, which explores one turn at a time and re-pays the whole growing context on
every step (a review ballooned to ~170k tokens / 80s of `ls`, `aeve_skeleton`,
`read`, and 19 blackboard pokes). But a review decomposes exactly like a build:
review file A, review file B, ... then synthesise. So we reuse the build's shape:

    MAP    one INDEPENDENT single-shot call per file (read it once, emit a section)
    REDUCE one final call that synthesises the sections into the overall review

N cheap parallel calls + one synthesis, no ReAct loop, no re-reading, no context
re-payment. Bounded by a modest concurrency cap so it never storms the provider.
"""
from __future__ import annotations

import asyncio
import os
from typing import Dict, List, Optional, Tuple

from memory.logger import get_logger

logger = get_logger(__name__)

_SRC_EXT = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java", ".c", ".h",
    ".cpp", ".hpp", ".cc", ".rb", ".php", ".cs", ".swift", ".kt", ".scala",
    ".sh", ".lua", ".dart",
}
_SKIP_DIRS = {"__pycache__", ".git", ".venv", "venv", "node_modules", ".aeve",
              ".pytest_cache", "dist", "build", ".mypy_cache", ".idea"}

_REVIEW_KW = (
    "review", "analyz", "audit", "critique", "assess", "evaluat",
    "what do you think", "feedback on", "go through the code",
    "explain the project", "explain the code", "is the code good",
    "quality of", "any bugs", "any issues", "look over",
)


def _ui(method: str, *args) -> None:
    """Best-effort live UI event (same stream the tool markers use), so the user
    sees per-file progress instead of a silent 'Researching' spinner."""
    try:
        from memory.ui_stream import stream_logger as _sl
        getattr(_sl, method)(*args)
    except Exception:
        pass


import re as _re
#: verbs that ask for CHANGES to the code. A request with any of these must go to
#: the write-capable pipeline, NOT the read-only reviewer -- otherwise
#: "review AND fix the bugs" would give a review and make no fixes.
_CHANGE_RE = _re.compile(
    r"\b(fix|fixe[sd]|refactor|re-?write|re-?implement|implement|add|change[sd]?|"
    r"updat(e|ing)|optimi[sz]e|patch|correct|migrat(e|ing)|delete|remove|rename|"
    r"edit|modif(y|ies)|apply|make (it|them|the)|clean up|improv(e|ing|ed|ement))\b")


def is_review_request(task: str) -> bool:
    """True ONLY for a read-only multi-file review/analysis question -- not a
    build, not a plain factual chat, and NOT a request that also asks to change
    the code (that needs the write-capable pipeline). Conservative on both ends:
    it needs an explicit review-intent phrase AND no change verb."""
    t = (task or "").lower()
    if not any(k in t for k in _REVIEW_KW):
        return False
    if _CHANGE_RE.search(t):
        return False                     # wants edits -> real pipeline, not review
    return True


# Generic words that are ALSO common directory names. A bug report is full of
# them ("ate up ALL my RAM", "the whole SYSTEM", "scan every PROCESS", "audit the
# CODEBASE"), and psutil/git/etc. genuinely have dirs called `all`, `arch`, `src`,
# `core`, `lib`, `tests`. Matching one of these narrows the audit to a tiny corner
# (the real bug: "psutil is broken" scoped to psutil/psutil/arch/ALL, 6 files) and
# then reports "no bugs" over 99% of the tree. A scope token must be DISTINCTIVE --
# the project's actual name -- so these are never allowed to be the scope target.
_SCOPE_STOP = {
    # structural / build dir names
    "all", "arch", "src", "source", "sources", "lib", "libs", "core", "common",
    "build", "dist", "bin", "obj", "out", "include", "includes", "internal",
    "utils", "util", "helpers", "tests", "test", "spec", "specs", "examples",
    "example", "docs", "doc", "assets", "data", "config", "configs", "scripts",
    "app", "apps", "pkg", "packages", "modules", "vendor", "third", "party",
    # generic English that appears in every bug report
    "the", "and", "for", "with", "code", "codebase", "library", "libraries",
    "folder", "folders", "directory", "project", "repo", "repository", "system",
    "memory", "ram", "cpu", "disk", "process", "processes", "file", "files",
    "function", "functions", "method", "methods", "loop", "loops", "bug", "bugs",
    "leak", "leaks", "error", "errors", "issue", "issues", "fix", "monitor",
    "metric", "metrics", "server", "client", "python", "completely", "broken",
    "returns", "value", "values", "nothing", "half", "audit", "please", "whatever",
}


def scope_root(root: str, task: str) -> str:
    """Narrow `root` to the sub-project the task actually NAMES (the workspace can
    hold chess, mygit, cpu8086, psutil side by side). Match only DISTINCTIVE tokens
    -- a project's real name -- never a generic word or a structural dir name, so
    "psutil is broken, it ate up ALL my RAM" scopes to the psutil package and NOT
    to psutil/psutil/arch/`all`. Among distinctive matches, prefer the one covering
    the MOST source (with a tie broken toward the deeper/more specific dir)."""
    import re
    toks = set(t for t in re.findall(r"[a-z0-9_][a-z0-9_\-]{2,}",
                                     (task or "").lower())
               if t not in _SCOPE_STOP)
    if not toks:
        return root
    root = os.path.abspath(root)
    all_src, matches = [], []
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in _SKIP_DIRS]
        adp = os.path.abspath(dp)
        if any(os.path.splitext(f)[1].lower() in _SRC_EXT for f in fns):
            all_src.append(adp)
        base = os.path.basename(adp).lower()
        # a structural dir never scopes even if the task happens to say the word
        if base in toks and base not in _SCOPE_STOP:
            matches.append(adp)
    # rank each match by how much source it CONTAINS (subtree count); the real
    # project dir contains the whole package, a stray deep match contains a sliver.
    def _coverage(m: str) -> int:
        return sum(1 for s in all_src if s == m or s.startswith(m + os.sep))

    best, best_key = None, (-1, -1)
    for m in matches:
        cov = _coverage(m)
        if cov == 0:
            continue                      # a named dir with no source under it
        key = (cov, len(m))               # most source, then deeper as tiebreak
        if key > best_key:
            best, best_key = m, key
    return best or root


def collect_source(root: str, max_files: int = 300,
                   max_bytes: int = 24000) -> Dict[str, str]:
    """{relpath: source} for the project's source files under `root`, skipping
    caches/vendored dirs and anything too large to be worth a per-file pass."""
    out: Dict[str, str] = {}
    root = os.path.abspath(root)
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in _SKIP_DIRS]
        for f in sorted(fns):
            if os.path.splitext(f)[1].lower() not in _SRC_EXT:
                continue
            p = os.path.join(dp, f)
            try:
                if os.path.getsize(p) > max_bytes * 4:
                    continue
                with open(p, "r", encoding="utf-8", errors="replace") as fh:
                    out[os.path.relpath(p, root).replace("\\", "/")] = \
                        fh.read()[:max_bytes]
            except Exception:
                continue
            if len(out) >= max_files:
                return out
    return out


_ENTRY = {"main.py", "__main__.py", "cli.py", "app.py", "server.py",
          "index.js", "index.ts", "run.py", "manage.py"}


def _rank_files(files: Dict[str, str]) -> List[str]:
    """Order files by likely importance so a big project reviews what matters
    first: entry points, then larger (more logic) modules; tests/`__init__`
    demoted. Keeps the deep-review budget on the code that carries the project."""
    def score(rel: str) -> float:
        base = os.path.basename(rel).lower()
        s = 0.0
        if base in _ENTRY:
            s += 10000
        low = rel.lower()
        if "test" in low or "conftest" in low:
            s -= 5000
        if base == "__init__.py":
            s -= 3000
        s += min(len(files[rel]), 20000) / 100.0        # size proxy for logic
        return s
    return sorted(files.keys(), key=lambda r: -score(r))


def _skeleton_of(rel: str, src: str) -> str:
    """Cheap structural summary (class/function signatures) -- NO model call.
    Used to cover the tail of a big project without a per-file review each."""
    import ast
    import re
    if rel.endswith(".py"):
        try:
            tree = ast.parse(src)
            out = []
            for n in ast.walk(tree):
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    args = ", ".join(a.arg for a in n.args.args)
                    out.append(f"def {n.name}({args})")
                elif isinstance(n, ast.ClassDef):
                    out.append(f"class {n.name}")
            if out:
                return "; ".join(out[:50])
        except Exception:
            pass
    sigs = [l.strip() for l in src.splitlines()
            if re.match(r"\s*(class |def |func |function |public |private |fn )", l)]
    return "; ".join(sigs[:50])


async def map_reduce_review(files: Dict[str, str], task: str, model: str,
                            budget=None, concurrency: int = 6,
                            fast_model: Optional[str] = None,
                            timeout: float = 60.0,
                            memory_context: str = "",
                            max_deep: int = 18) -> str:
    """MAP one single-shot review per file, then REDUCE to an overall review.

    The per-file MAP runs on `fast_model` (a cheap/fast model -- reviewing one
    file needs speed, not the flagship); only the final synthesis uses `model`.
    Each call is timeout-bounded so one slow/hung endpoint can't stall the whole
    fan-out (it just drops that file's section)."""
    from thinking.llm import acompletion
    if not files or not model:
        return ""
    map_model = (fast_model or model)
    sem = asyncio.Semaphore(max(1, concurrency))

    # SCALE: deep-review only the top `max_deep` files by importance; the rest of
    # a big project is covered STRUCTURALLY (skeletons, no per-file model call) so
    # a 500-file repo costs ~max_deep calls, not 500. Nothing is silently dropped:
    # the tail is summarised and the coverage is stated in the review.
    ranked = _rank_files(files)
    deep = ranked[:max_deep]
    tail = ranked[max_deep:]
    _done = [0]
    if tail:
        _ui("log_thought", f"Reviewing the {len(deep)} most important files in "
            f"depth; {len(tail)} more covered by structure (big-project mode)…")
    else:
        _ui("log_thought", f"Reviewing {len(deep)} files in parallel "
            f"(single-shot per file, no research loop)…")

    async def _review_one(rel: str, src: str) -> Tuple[str, str]:
        async with sem:
            _ui("log_tool_call", "review", {"file": rel})
            sysmsg = ("You are a senior code reviewer. Review ONE file for "
                      "correctness, likely bugs, and how well it fits its role. "
                      "AT MOST 5 tight bullet points, each one line, cite a line "
                      "number when useful. Skip anything that's fine -- only call "
                      "out what matters. No praise padding, no restating the code.")
            usr = f"PROJECT REQUEST: {task}\n\nFILE `{rel}`:\n{src}"
            try:
                r = await asyncio.wait_for(acompletion(
                    map_model, [{"role": "system", "content": sysmsg},
                                {"role": "user", "content": usr}],
                    temperature=0.0, max_tokens=400, budget=budget,
                    phase="research"), timeout=timeout)
                _done[0] += 1
                _ui("log_tool_result", "review",
                    f"reviewed {rel}  ({_done[0]}/{len(deep)})")
                return rel, (r.choices[0].message.content or "").strip()
            except Exception as e:
                logger.debug(f"review worker failed/timed out on {rel}: {e}")
                _done[0] += 1
                _ui("log_tool_result", "review", f"skipped {rel} ({e})")
                return rel, ""

    sections = await asyncio.gather(*[_review_one(r, files[r]) for r in deep])
    per_file = "\n\n".join(f"### {rel}\n{txt}" for rel, txt in sections if txt)
    if not per_file:
        return ""
    # structural summary of the tail (cheap, no model calls)
    tail_struct = "\n".join(f"- {rel}: {_skeleton_of(rel, files[rel])[:300]}"
                            for rel in tail) if tail else ""
    _ui("log_thought", "Synthesising the overall review…")

    # REDUCE: one synthesis pass over the per-file notes.
    sysmsg = ("You are a senior reviewer writing the OVERALL review of a project "
              "from per-file notes. Produce: a 2-3 sentence summary; the biggest "
              "issues and risks, RANKED; what is done well; and concrete next "
              "steps. Tie observations across files (mismatched contracts, "
              "missing wiring). Use the REMEMBERED CONTEXT (the project's spec / "
              "prior build decisions) to judge whether the code meets its intent. "
              "Concise and honest -- no filler.")
    _mem = (memory_context or "").strip()
    usr = (f"PROJECT REQUEST: {task}\n\n"
           + (f"REMEMBERED CONTEXT (spec / prior decisions):\n{_mem[:4000]}\n\n"
              if _mem and _mem != "No previous context available." else "")
           + f"DEEP-REVIEWED FILES ({len(deep)}):\n{per_file}"
           + (f"\n\nOTHER FILES (structure only, not deep-reviewed — flag any that "
              f"look risky and worth a closer look):\n{tail_struct[:6000]}"
              if tail_struct else ""))
    overall = ""
    try:
        r = await asyncio.wait_for(acompletion(
            model, [{"role": "system", "content": sysmsg},
                    {"role": "user", "content": usr}],
            temperature=0.0, max_tokens=1400, budget=budget, phase="research"),
            timeout=timeout * 2)
        overall = (r.choices[0].message.content or "").strip()
    except Exception as e:
        logger.debug(f"review synthesis failed: {e}")

    _cov = (f"_Coverage: {len(deep)} files deep-reviewed, {len(tail)} more "
            f"summarised by structure._\n\n" if tail else "")
    if overall:
        return f"{_cov}{overall}\n\n---\n\n## Per-file notes\n\n{per_file}"
    return _cov + per_file
