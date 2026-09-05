"""
Cheap-first error repair for generated code.

The cost ladder for a broken build:

    deterministic auto-fix (free)  ->  small LOCAL model (cheap, most mechanical
    errors)  ->  big model / subagent (rare, the hard ones)

This module is the MIDDLE rung. Errors -- as opposed to logic bugs -- have
local, pattern-shaped fixes (a wrong import name, an undefined symbol, a stray
token), which a small local model handles well. Every fix it makes is re-run
through ALL the deterministic checks by the caller; a fix that does not verify
is discarded and the error escalates. The small model is never trusted blind.

How a fix is applied: the model is shown ONLY the smallest bounded region around
the error -- the enclosing function/class block (Python-exact via `ast`, or
tree-sitter for every other language), or a tight line-window for a module-scope
error (a bad import, a top-level name) -- plus its relations (aeve_read's anchor
bundle), and asked for a minimal aider-style SEARCH/REPLACE edit: only the
changed lines, never the whole block or file, so its INPUT and OUTPUT are both
cheap. Multiple broken regions in one file are each fixed on their own, so a
second broken function no longer forces a whole-file rewrite. That edit goes
through `aeve_edit`, the project's proven scoped editor (whitespace-flexible,
batch-scoped, ~98% first-try on the aider benchmark); the fixer computes the
`batches` itself from the region, so the weak model never has to. The whole file
is sent ONLY as a last resort for a Python file so broken it will not parse into
regions at all.

Resources: the model warms up the moment the FIRST error is seen (not on clean
builds), and fixes run SERIALLY by default -- only parallel when the machine has
>= 16 GB RAM, so a single small model never gets multiplied past the budget.
"""
from __future__ import annotations

import ast
import asyncio
import os
import re
from typing import Dict, List, Optional, Tuple

from memory.logger import get_logger

logger = get_logger(__name__)

BATCH = 50                      #: must match aeve_anchor.line_journal.BATCH
_PARALLEL_RAM_GB = 16           #: only fan out LOCAL-model fixes on a machine this big


def _fix_concurrency(default: int = 8) -> int:
    """Max files fixed at once. Kept modest so a big fix batch doesn't overrun the
    provider's rate limit. Configurable via config.fixer_concurrency or
    api_concurrency; env AEVE_FIX_CONCURRENCY wins."""
    import os as _os
    v = _os.environ.get("AEVE_FIX_CONCURRENCY")
    if v and v.isdigit() and int(v) > 0:
        return int(v)
    try:
        from config import DEFAULT_CONFIG as _cfg
        for attr in ("fixer_concurrency", "api_concurrency"):
            n = int(getattr(_cfg, attr, 0) or 0)
            if n > 0:
                return max(1, min(n, 16))
    except Exception:
        pass
    return default

#: Local model prefixes -- served from THIS machine's RAM, so fanning out N of
#: them at once is memory-bound (hence the RAM gate). A hosted API model is NOT:
#: parallel fixes there are bounded by the provider's concurrency (the api
#: semaphore in llm.py), and local RAM is irrelevant. Gating remote fixes on RAM
#: is what serialised the region fixer into a slow read→edit→read→edit grind.
_LOCAL_PREFIXES = ("ollama/", "ollama_chat/", "local/", "lm_studio/",
                   "lmstudio/", "llamacpp/", "llama_cpp/", "vllm/", "text-completion-openai/")


def _is_remote_model(model: str) -> bool:
    """True for a hosted API model (deepinfra, openai, anthropic, gemini, …);
    False for a model served locally from this machine's memory."""
    m = (model or "").strip().lower()
    return bool(m) and not m.startswith(_LOCAL_PREFIXES)

_LANG_BY_EXT = {
    ".py": "python", ".js": "javascript", ".jsx": "javascript",
    ".ts": "typescript", ".tsx": "typescript", ".go": "go", ".rs": "rust",
    ".java": "java", ".c": "c", ".h": "c", ".cpp": "cpp", ".cc": "cpp",
    ".hpp": "cpp", ".rb": "ruby", ".php": "php", ".cs": "csharp",
    ".swift": "swift", ".kt": "kotlin", ".scala": "scala", ".sh": "bash",
}


def _lang_of(path: str) -> str:
    return _LANG_BY_EXT.get(os.path.splitext(path)[1].lower(), "")


def _rec_fix_error(rel: str, label: str, kind: str, detail: str = "") -> None:
    """Record a region edit that failed to apply to the flight recorder, so an
    'edit error' is traceable to file + region + reason on disk. Never raises."""
    try:
        from memory.runlog import runlog
        runlog.log("fix_error", file=rel, region=label, reason=kind,
                   detail=detail[:200])
    except Exception:
        pass


def _total_ram_gb() -> float:
    """Best-effort total RAM in GB. Unknown -> 0.0, which keeps fixes serial."""
    try:
        import psutil
        return psutil.virtual_memory().total / (1024 ** 3)
    except Exception:
        pass
    try:
        return (os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
                ) / (1024 ** 3)          # POSIX only; Windows raises -> 0.0
    except Exception:
        return 0.0


# --------------------------------------------------------------------------- #
# Warm-up (best-effort; fired on the FIRST error, never on a clean build)
# --------------------------------------------------------------------------- #
async def warm_up(model: Optional[str]) -> None:
    """Fire a 1-token request so the local model is resident before it's used.

    Fire-and-forget from the caller (do not await on the hot path). Silent on
    any failure -- a warm-up that cannot run must never disturb the build.
    """
    if not model:
        return
    try:
        from thinking.llm import acompletion
        await acompletion(
            model,
            messages=[{"role": "user", "content": "ready"}],
            temperature=0.0, max_tokens=1)
        logger.debug(f"fixer model warmed: {model}")
    except Exception as e:
        logger.debug(f"fixer warm-up skipped ({e})")


# --------------------------------------------------------------------------- #
# Error normalisation
# --------------------------------------------------------------------------- #
_TRACE_FILE_LINE = re.compile(r'File "([^"]+)", line (\d+)')
#: the near-universal compiler format: path:line[:col]: message
_FILELINE = re.compile(r'^\s*([^\s:][^:]*?):(\d+)(?::\d+)?:\s*(.*)$')


def parse_traceback(text: str, root: str) -> List[Dict]:
    """Pull {file, line, message} rows out of a Python traceback OR a generic
    `path:line:col: message` compiler dump. Best-effort and lossy -- anything it
    cannot localise is simply not returned (the caller still has the raw text)."""
    root = os.path.abspath(root)
    out: List[Dict] = []
    last_msg = (text.strip().splitlines() or [""])[-1][:300]
    for m in _TRACE_FILE_LINE.finditer(text or ""):
        f, ln = m.group(1), int(m.group(2))
        if f.startswith("<") or "<frozen" in f:
            continue                      # <frozen ...>, <string>, <stdin>
        if os.path.isabs(f) and not os.path.abspath(f).startswith(root):
            continue                      # skip stdlib / site-packages frames
        out.append({"file": f, "line": ln, "message": last_msg})
    if out:
        # Python traceback: these are the STACK FRAMES of ONE exception, outermost
        # first and deepest last. The defect is the DEEPEST in-root frame; the
        # earlier frames are correct CALLERS we must not "fix". Return just that
        # one (keeping one-per-file used to hand the caller-site back as a bug too).
        return [out[-1]]
    # Generic compiler dump: each matching line is an INDEPENDENT error. Keep every
    # distinct (file, line) — collapsing to one-per-file silently dropped all but
    # the last error in a file, defeating the per-error region fixer downstream.
    dedup: Dict[tuple, Dict] = {}
    for line in (text or "").splitlines():
        m = _FILELINE.match(line)
        if m:
            f, ln = m.group(1), int(m.group(2))
            dedup[(os.path.abspath(os.path.join(root, f)), ln)] = {
                "file": f, "line": ln, "message": m.group(3)[:300]}
    return list(dedup.values())


# --------------------------------------------------------------------------- #
# Block extraction + edit parsing
# --------------------------------------------------------------------------- #
def _enclosing_block_py(source: str, line: int):
    """(block_text, symbol_name, start_line, end_line) for the top-level def/
    class enclosing `line`, or None if the file does not parse or `line` is at
    module scope."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    lines = source.splitlines(keepends=True)
    hit = None
    for node in getattr(tree, "body", []):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            start = node.lineno
            end = getattr(node, "end_lineno", start) or start
            if start <= line <= end:
                hit = (start, end, node.name)
    if not hit:
        return None
    start, end, name = hit
    return "".join(lines[start - 1:end]), name, start, end


def _enclosing_block_ts(source: str, line: int, lang: str):
    """(block_text, symbol, start, end) for the enclosing function/class in ANY
    tree-sitter language, via aeve_flow's cpg. The Block's end is estimated from
    the max end-line of the nodes it (and its children) contain -- bounded, and
    always better than the whole file. None if nothing encloses `line`."""
    try:
        from aeve_flow.cpg_ts import build_graph_safe
        root, _ok, _reason, _stats = build_graph_safe(source, lang)
    except Exception:
        return None
    if root is None:
        return None
    lines = source.splitlines(keepends=True)
    best = None
    for b in root.walk():
        if b.kind not in ("function", "class") or not getattr(b, "line", 0):
            continue
        start = b.line
        ends = [start]
        for sub in b.walk():                      # this block + nested children
            if getattr(sub, "line", 0):
                ends.append(sub.line)
            for n in getattr(sub, "nodes", []):
                if getattr(n, "end_line", 0):
                    ends.append(n.end_line)
        end = max(ends)
        if start <= line <= end:
            span = end - start
            if best is None or span < best[-1]:
                text = "".join(lines[start - 1:end])
                best = (text, b.name, start, end, span)
    return best[:4] if best else None


def _enclosing_block(source: str, line: int, lang: str):
    """Smallest enclosing function/class block around `line`, Python-exact first
    then tree-sitter for every other language. None at module scope."""
    if lang == "python":
        b = _enclosing_block_py(source, line)
        if b:
            return b
    return _enclosing_block_ts(source, line, lang)


def _line_window(source: str, line: int, radius: int = 12):
    """(text, label, start, end): a tight window around `line` -- used for a
    module-scope error (a bad import, a top-level name) that sits in no
    function/class block, so we still never ship the whole file to the model."""
    lines = source.splitlines(keepends=True)
    n = len(lines) or 1
    ln = min(max(1, line or 1), n)
    lo = max(1, ln - radius)
    hi = min(n, ln + radius)
    return "".join(lines[lo - 1:hi]), f"lines {lo}-{hi}", lo, hi


def _batches_for(start_line: int, end_line: int) -> List[int]:
    """The aeve_edit batch numbers (BATCH lines each, 1-indexed) spanning a line
    range, widened by one on each side so a block straddling a boundary is
    covered."""
    lo = max(1, (start_line - 1) // BATCH + 1 - 1)
    hi = (end_line - 1) // BATCH + 1 + 1
    return list(range(lo, hi + 1))


_SR_BLOCK = re.compile(
    r"<{3,}\s*SEARCH\s*\n(.*?)\n={3,}\s*\n(.*?)\n>{3,}\s*REPLACE",
    re.S | re.I)


def _parse_edits(text: str) -> List[Tuple[str, str]]:
    """Parse aider-style SEARCH/REPLACE blocks into (search, replace) pairs."""
    out = []
    for m in _SR_BLOCK.finditer(text or ""):
        search, replace = m.group(1), m.group(2)
        if search.strip():
            out.append((search, replace))
    return out


def _norm(s: str) -> str:
    return " ".join(s.split())


def _snap_search(search: str, region_text: str) -> Optional[str]:
    """Return the EXACT slice of `region_text` the model's SEARCH refers to, even
    when the model got whitespace/a character wrong -- so aeve_edit's match can't
    miss (the #1 cause of `SEARCH block not found`). Exact substring wins; else
    the best whitespace-normalised run of lines, if confident enough. None when
    nothing in the region plausibly matches (a hallucinated SEARCH)."""
    import difflib
    s = (search or "").strip("\n")
    if not s.strip():
        return None
    if s in region_text:
        return s
    rlines = region_text.splitlines()
    slines = s.splitlines()
    n = len(slines)
    if not rlines or n == 0:
        return None
    n = min(n, len(rlines))
    target = [_norm(x) for x in slines[:n]]
    best, best_ratio = None, 0.0
    for i in range(0, len(rlines) - n + 1):
        window = rlines[i:i + n]
        ratio = difflib.SequenceMatcher(
            None, target, [_norm(x) for x in window]).ratio()
        if ratio > best_ratio:
            best_ratio, best = ratio, window
    if best is not None and best_ratio >= 0.6:
        return "\n".join(best)
    return None


#: names that are library/builtin CALLS, never a DEFINED symbol in the file. When
#: a region's "symbol" is one of these (an invariant/anti-pattern fix sits right on
#: a malloc/free/socket line), looking it up with aeve_read only produces a
#: "marker not found" tool-failure logged 100+ times. Skip them.
_NOT_A_SYMBOL = {
    "malloc", "calloc", "realloc", "reallocf", "free", "alloca", "strdup",
    "strndup", "memcpy", "memmove", "memset", "strcpy", "strncpy", "strcat",
    "socket", "connect", "bind", "recv", "send", "open", "close", "read", "write",
    "fopen", "fclose", "fread", "fwrite", "printf", "sprintf", "snprintf",
    "Py_INCREF", "Py_DECREF", "Py_XDECREF", "Py_XINCREF", "Py_CLEAR",
    "PyMem_Malloc", "PyMem_Free", "PyList_New", "PyList_Append", "PyDict_New",
    "if", "for", "while", "switch", "return", "sizeof",
}


async def _relations(rel_path: str, symbol: str) -> str:
    # A library call (malloc/free/socket/Py_DECREF) is never a definition to read;
    # trying floods the run log with "marker not found" failures for no context.
    if not symbol or symbol in _NOT_A_SYMBOL:
        return ""
    try:
        from thinking.executor import execute_tool
        r = str(await execute_tool("aeve_read",
                                   {"file": rel_path, "marker": symbol}) or "")
        if r and not r.startswith("Error"):
            return r[:2000]
    except Exception:
        pass
    return ""


def _strip_fences(text: str) -> str:
    t = (text or "").strip()
    m = re.search(r"```[a-zA-Z0-9_+.\-]*\n(.*?)```", t, re.S)
    return m.group(1).strip("\n") if m else t


# --------------------------------------------------------------------------- #
# Per-file repair
# --------------------------------------------------------------------------- #
async def _bill(budget, model, resp):
    if budget is None:
        return
    try:
        budget.record(model, resp, phase="verify")
    except Exception:
        pass


async def _fix_region(root: str, rel: str, lang: str, region_text: str,
                      label: str, s_line: int, e_line: int, symbol: str,
                      gerrs: List[Dict], model: str, budget) -> bool:
    """SEARCH/REPLACE fix for ONE bounded region (a block or a line window). The
    model is shown ONLY the region -- never the whole file -- and its output is
    the changed lines, applied through aeve_edit scoped to the region's batches."""
    from thinking.executor import execute_tool
    from thinking.llm import acompletion
    errlist = "\n".join(
        f"- line {e.get('line', '?')}: {str(e.get('message', '')).strip()[:200]}"
        for e in gerrs)
    relations = await _relations(rel, symbol) if symbol else ""
    sysmsg = (
        f"You are a precise {lang} bug-fixer. You get ONE region of a {lang} file "
        f"that fails a checker, plus the errors. Reply with ONLY minimal aider-"
        f"style SEARCH/REPLACE edits that clear the errors -- each exactly:\n"
        f"<<<<<<< SEARCH\n<lines copied verbatim from the region>\n=======\n"
        f"<the corrected lines>\n>>>>>>> REPLACE\n"
        f"Copy the SEARCH lines EXACTLY from the region. Change as little as "
        f"possible. No prose, no other code.")
    usr = (f"ERRORS:\n{errlist}\n\n"
           + (f"RELATED SYMBOLS (context, do not edit):\n{relations}\n\n"
              if relations else "")
           + f"REGION ({label}):\n{region_text}")
    try:
        # BOUND the model call: a single region fix must not hang the whole run on
        # a provider latency spike (Pro has hit 85s+; an unbounded call read as
        # "stuck for 2 minutes"). Time out and move on -- the other regions/files
        # still get fixed, and a missed one is re-surfaced by the re-audit.
        resp = await asyncio.wait_for(acompletion(
            model, messages=[{"role": "system", "content": sysmsg},
                             {"role": "user", "content": usr}],
            temperature=0.0, max_tokens=1000), timeout=60.0)
        await _bill(budget, model, resp)
        edits = _parse_edits(resp.choices[0].message.content or "")
    except asyncio.TimeoutError:
        logger.warning(f"fixer(region) timed out (>60s) on {rel} ({label}); skipping.")
        return False
    except Exception as e:
        logger.debug(f"fixer(region) call failed on {rel}: {e}")
        return False
    if not edits:
        return False
    # SNAP each SEARCH to the real region text before applying -- a weak model
    # rarely copies the SEARCH lines byte-exact (a space, a quote), which is why
    # aeve_edit reported `SEARCH block not found`. We replace the model's SEARCH
    # with the exact file slice it meant; a SEARCH that matches nothing in the
    # region (a hallucination) is dropped rather than sent to fail.
    snapped = []
    for se, rp in edits:
        real = _snap_search(se, region_text)
        if real is None:
            logger.debug(f"fixer: dropped an unmatchable SEARCH in {rel} ({label})")
            continue
        snapped.append((real, rp))
    if not snapped:
        return False
    payload = {"edits": [
        {"file": rel, "batches": _batches_for(s_line, e_line),
         "search_block": se, "replace_block": rp} for se, rp in snapped]}
    try:
        res = str(await execute_tool("aeve_edit", payload))
        if not res.startswith("Error") and "applied" in res.lower():
            logger.info(f"fixer: aeve_edit applied in {rel} ({label}, "
                        f"{len(snapped)} edit(s))")
            return True
        # An edit that didn't land is the concrete "edit error" the user sees.
        # WARNING (not debug) + a recorder event, so it's on disk with the file,
        # region and reason -- usually a SEARCH block that didn't match the source.
        logger.warning(f"fixer: aeve_edit did NOT apply in {rel} ({label}): "
                       f"{res[:200]}")
        _rec_fix_error(rel, label, "not-applied", res[:200])
    except Exception as e:
        logger.warning(f"fixer: aeve_edit raised on {rel} ({label}): "
                       f"{type(e).__name__}: {e}")
        _rec_fix_error(rel, label, type(e).__name__, str(e)[:200])
    return False


async def _fix_one_file(root: str, abspath: str, errs: List[Dict],
                        model: str, budget) -> bool:
    """Repair one file WITHOUT ever sending the whole file to the model. Each
    error is routed to its smallest bounded region -- the enclosing function/
    class block (Python-exact, or tree-sitter for any other language), or a tight
    line-window for a module-scope error -- and multiple regions in one file are
    each fixed on their own. Only a genuinely unparseable Python file (no block,
    no window edit landed) uses a whole-file rewrite as the last resort."""
    from thinking.executor import execute_tool, workspace_root
    from thinking.llm import acompletion

    try:
        with open(abspath, "r", encoding="utf-8") as fh:
            source = fh.read()
    except Exception:
        return False
    # rel is used as the `file` arg to aeve_edit/aeve_read, which resolve against
    # the WORKSPACE root -- NOT the fixer's `root`. When an audit is scoped to a
    # sub-project (root = .../test3/ultrajson) those differ, so a rel relative to
    # `root` ("setup.py") resolved to .../test3/setup.py and the edit failed with
    # "file not found". Make rel workspace-relative so the tools find the real
    # file. Identical to the old behaviour when root IS the workspace.
    try:
        _ws = workspace_root()
        rel = os.path.relpath(abspath, _ws)
        if rel.startswith(".."):          # abspath outside workspace -> fall back
            rel = os.path.relpath(abspath, root)
    except Exception:
        rel = os.path.relpath(abspath, root)
    lang = _lang_of(abspath)

    # group each error into its smallest bounded region (dedupe by line span)
    regions: Dict[Tuple[int, int], Dict] = {}
    for e in errs:
        ln = int(e.get("line") or 0)
        b = _enclosing_block(source, ln, lang) if ln else None
        if b:
            text, symbol, s, en = b
            label = f"block `{symbol}`, lines {s}-{en}"
        else:
            text, label, s, en = _line_window(source, ln or 1)
            symbol = ""
        r = regions.get((s, en))
        if r is None:
            regions[(s, en)] = {"text": text, "label": label, "s": s, "e": en,
                                "symbol": symbol, "errs": [e]}
        else:
            r["errs"].append(e)

    changed = False
    for r in regions.values():
        if await _fix_region(root, rel, lang, r["text"], r["label"], r["s"],
                             r["e"], r["symbol"], r["errs"], model, budget):
            changed = True
    if changed:
        return True

    # ---- last resort: a Python file that does not even parse (no region edit
    # landed). Only here is the whole file worth sending. ------------------- #
    parses = True
    if lang == "python":
        try:
            ast.parse(source)
        except SyntaxError:
            parses = False
    if parses:
        return False
    errlist = "\n".join(
        f"- line {e.get('line', '?')}: {str(e.get('message', '')).strip()[:200]}"
        for e in errs)
    sysmsg = (f"You are a precise {lang} bug-fixer. The file below has a syntax "
              f"error and could not be parsed into regions. Return ONLY the "
              f"COMPLETE corrected file -- minimal change to clear the errors, "
              f"keep everything else identical, no prose, no fences.")
    usr = f"ERRORS:\n{errlist}\n\nFILE `{rel}`:\n{source}"
    try:
        resp = await acompletion(
            model, messages=[{"role": "system", "content": sysmsg},
                             {"role": "user", "content": usr}],
            temperature=0.0, max_tokens=4000)
        await _bill(budget, model, resp)
        new_source = _strip_fences(resp.choices[0].message.content or "")
    except Exception as e:
        logger.debug(f"fixer(file) call failed on {rel}: {e}")
        return False
    if new_source.strip() and new_source.strip() != source.strip():
        try:
            await execute_tool("aeve_write",
                               {"file": rel, "overwrite": True, "content": new_source})
            logger.info(f"fixer: whole-file rewrite (unparseable) {rel}")
            return True
        except Exception as e:
            logger.debug(f"fixer write failed on {rel}: {e}")
    return False


async def repair_errors(workspace: str, errors: List[Dict], model: str,
                        budget=None) -> int:
    """Try to fix `errors` with the small local `model`. Returns the number of
    files it rewrote. Does NOT verify -- the caller re-runs every deterministic
    check afterwards and escalates whatever still fails.

    Fixes run SERIALLY unless the machine has >= 16 GB RAM, so one small model is
    never multiplied past the memory budget.
    """
    if not model or not errors:
        return 0
    from thinking.executor import workspace_root

    root = os.path.abspath(workspace or workspace_root())
    by_file: Dict[str, List[Dict]] = {}
    for e in errors:
        f = e.get("file") or ""
        p = os.path.abspath(f if os.path.isabs(f) else os.path.join(root, f))
        if p.endswith(tuple(_LANG_BY_EXT)) and os.path.isfile(p):
            by_file.setdefault(p, []).append(e)
    if not by_file:
        return 0

    items = list(by_file.items())
    # Fan out across files when it's safe to: a hosted API model is bounded by the
    # provider's concurrency (the api semaphore), so parallelise regardless of
    # local RAM; a LOCAL model competes for this machine's memory, so keep the RAM
    # gate for it. This is what turns the per-file read→edit grind into one pass.
    remote = _is_remote_model(model)
    ram = _total_ram_gb()
    if len(items) > 1 and (remote or ram >= _PARALLEL_RAM_GB):
        why = "remote API model" if remote else f"{ram:.0f} GB RAM"
        # BOUND the fan-out. Firing 34 files at once overruns the provider's rate
        # limit (a wave of 429s the backoff then has to unwind); a modest cap keeps
        # the pipe full without tripping it. The global api lock still applies on
        # top of this.
        cap = _fix_concurrency()
        logger.info(f"fixer: {why} -> fixing {len(items)} files "
                    f"({cap} at a time)")
        sem = asyncio.Semaphore(cap)

        async def _bounded(p, errs):
            async with sem:
                return await _fix_one_file(root, p, errs, model, budget)

        results = await asyncio.gather(
            *[_bounded(p, errs) for p, errs in items], return_exceptions=True)
        return sum(1 for r in results if r is True)
    # serial (default: a local model on a small machine)
    fixed = 0
    for p, errs in items:
        try:
            if await _fix_one_file(root, p, errs, model, budget):
                fixed += 1
        except Exception as e:
            logger.debug(f"fixer: {p} raised {e}")
    return fixed
