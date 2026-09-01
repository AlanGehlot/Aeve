"""
analyzer.py -- the ANALYZE half of the collect->tree->analyze design.

A single flat agent over a whole repo is expensive and its attention dilutes; N
blind per-file agents spray junk. This is a BOUNDED NESTED AGENT TREE over the
deterministic evidence tree (evidence_tree.py), with JSON as the interchange:

    TRIAGE      one cheap agent reads the FILE-LEVEL map (roles, relevance,
                function names, risk-tag counts -- NO code) and picks the few
                files worth deep analysis, with a focus per file.   [skipped for
                small repos -- then every kept file is analysed directly]
    DEEP        one agent PER picked file, in parallel, sees ONLY that file's
                detail (defs + risky code slices) and returns JSON findings.
    SYNTHESIZE  one agent merges the per-file findings, ties related ones across
                files, drops dups/weak, and emits the final ranked list.

Why nested: TRIAGE sees summaries (tiny), each DEEP agent sees one slice (not the
whole repo), and only suspicious subtrees get the expensive pass -- so tokens
scale with the *relevant* surface, not the repo size, and the leaves run in
parallel. Output feeds the existing strict-verify -> region-fixer, so nothing is
edited without confirmation.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Dict, List, Optional

try:
    from memory.logger import get_logger
    logger = get_logger(__name__)
except Exception:
    import logging
    logger = logging.getLogger("analyzer")

from thinking import evidence_tree as _et


def _ui(method: str, *args) -> None:
    try:
        from memory.ui_stream import stream_logger as _sl
        getattr(_sl, method)(*args)
    except Exception:
        pass


def _rec_analyze_error(label: str, model: str, kind: str, detail: str = "") -> None:
    """Record a failed/empty analyze agent to the flight recorder so a run that
    silently produced few findings can be traced to WHICH agent failed and why
    (rate-limit, timeout, unparseable reply). Never raises."""
    try:
        from memory.runlog import runlog
        runlog.log("analyze_error", label=label, model=model, reason=kind,
                   detail=detail[:300])
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# renderers -- each LEVEL gets only what it needs (token discipline)
# --------------------------------------------------------------------------- #
def _render_file_map(tree: Dict) -> str:
    """TRIAGE input: file-level map only -- no code, no hotspot lines."""
    L = ["# FILE MAP (role · relevance · functions · risk tags)"]
    b = tree.get("build", {})
    if b.get("files"):
        L.append(f"BUILD: {', '.join(b['files'])}  flags={', '.join(b.get('flags', []))}")
    # Build files are listed HERE too (not just in the BUILD facts line) so triage
    # can actually PICK them for deep analysis -- a compiler-flag bug lives in one.
    for f in tree.get("files", []):
        tags = {}
        for h in f["hotspots"]:
            tags[h["tag"]] = tags.get(h["tag"], 0) + 1
        tagstr = ", ".join(f"{k}×{v}" for k, v in sorted(tags.items(),
                                                         key=lambda x: -x[1])[:6])
        fns = ", ".join(d.split(" ")[0] for d in f["defs"][:8])
        L.append(f"- {f['path']} [{f['lang']}·{f['role']}·rel{f['relevance']}] "
                 f"fns: {fns or '—'} | risks: {tagstr or '—'}")
    return "\n".join(L)


def _ts_lang(path: str, fallback: str = "") -> str:
    """Map a path to the tree-sitter language name SymbolTable/aeve_read expect.
    Reuse the executor's canonical guesser (80+ langs); fall back to a small map."""
    try:
        from thinking.executor import _guess_lang
        g = _guess_lang(path)
        if g:
            return g
    except Exception:
        pass
    ext = os.path.splitext(path)[1].lower()
    return {".c": "c", ".h": "c", ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp",
            ".hpp": "cpp", ".py": "python", ".js": "javascript", ".jsx": "javascript",
            ".ts": "typescript", ".tsx": "typescript", ".go": "go", ".rs": "rust",
            ".java": "java", ".rb": "ruby", ".php": "php", ".cs": "csharp",
            ".swift": "swift", ".kt": "kotlin"}.get(ext, fallback)


def _symbols(path: str, src: str) -> List[tuple]:
    """(start_line, end_line, name) for every enclosing unit in the file, via the
    LANGUAGE-AGNOSTIC tree-sitter symbol table -- the SAME primitive aeve_read uses,
    so this works for 80+ languages, not just Python."""
    lang = _ts_lang(path)
    if not lang:
        return []
    try:
        from aeve_anchor.symbol_table import SymbolTable
        t = SymbolTable(src, lang)
    except Exception as e:
        logger.debug(f"symbol table unavailable for {path}: {e}")
        return []
    out = []
    for u in getattr(t, "markers", {}).values():
        s = getattr(u, "unit_start_line", None)
        if getattr(u, "qualified_name", None) and s:
            out.append((s, getattr(u, "unit_end_line", None) or s, u.qualified_name))
    out.sort(key=lambda x: x[0])
    return out


def _render_file_detail(f: Dict, src: str, terms=(), *, window: int = 6,
                        max_slices: int = 12, max_units: int = 8,
                        max_lines: int = 600) -> str:
    """DEEP input: ONE file's structure + the RELEVANT enclosing functions.

    Not a keyhole (±N lines misses any logic bug off a flagged line) and not the
    whole file (a token eater). Instead, like aeve_read: pull the ENCLOSING unit
    (function/class) for each site that matters -- a hotspot line, or a symbol the
    report names -- via the language-agnostic tree-sitter symbol table, and show
    those units whole so the agent can follow the control flow that hides the bug.
    Falls back to widened windows only when the file has no symbol structure."""
    L = [f"FILE `{f['path']}` [{f['lang']}·{f['role']}]"]
    if f["includes"]:
        L.append("includes: " + ", ".join(f["includes"]))
    if f["defs"]:
        L.append("functions: " + ", ".join(f["defs"]))
    lines = src.splitlines()
    hot_lines = [h["line"] for h in f["hotspots"]]
    terms_lc = [t.lower() for t in terms if len(t) >= 4]

    units = _symbols(f["path"], src)
    if units:
        # RELEVANT units: those enclosing a hotspot line, or whose name matches a
        # report term. Preserve file order; cap by count and total lines.
        picked, seen = [], set()

        def _add(u):
            key = (u[0], u[1])
            if key not in seen:
                seen.add(key); picked.append(u)

        for (s, e, name) in units:
            if any(s <= ln <= e for ln in hot_lines):
                _add((s, e, name))
        for (s, e, name) in units:
            nl = name.lower()
            if any(t in nl for t in terms_lc):
                _add((s, e, name))
        # if nothing matched but there ARE hotspots, fall back to windows below;
        # if there are simply no hotspots/terms, show the first few units.
        if not picked and not hot_lines:
            picked = units[:max_units]

        if picked:
            picked.sort(key=lambda x: x[0])
            hotset = set(hot_lines)
            budget = max_lines
            for (s, e, name) in picked[:max_units]:
                e = min(e, s + 200)                    # guard a giant unit
                if budget <= 0:
                    L.append("\n… (more units omitted; line budget reached)")
                    break
                L.append(f"\n-- {name}  (L{s}-{e}) --")
                for i in range(s, min(e, len(lines)) + 1):
                    mark = ">>" if i in hotset else "  "
                    L.append(f"{mark}{i:>5}| {lines[i-1]}")
                    budget -= 1
            return "\n".join(L)

    # FALLBACK: no symbol structure (or nothing picked) -> widened hotspot windows.
    seen_spans = []
    for h in f["hotspots"][:max_slices]:
        ln = h["line"]
        lo, hi = max(1, ln - window), min(len(lines), ln + window)
        if any(a <= ln <= b for a, b in seen_spans):
            continue
        seen_spans.append((lo, hi))
        L.append(f"\n-- around L{ln} [{h['tag']}] --")
        for i in range(lo, hi + 1):
            mark = ">>" if i == ln else "  "
            L.append(f"{mark}{i:>5}| {lines[i-1]}")
    return "\n".join(L)


def _extract_json(text: str) -> Optional[dict]:
    """Best-effort JSON object out of a model reply (fences, prose, trailing junk)."""
    if not text:
        return None
    t = text.strip()
    t = re.sub(r"^```(?:json)?|```$", "", t, flags=re.I | re.M).strip()
    # first balanced {...}
    start = t.find("{")
    if start < 0:
        return None
    depth = 0
    for i in range(start, len(t)):
        if t[i] == "{":
            depth += 1
        elif t[i] == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(t[start:i + 1])
                except Exception:
                    break
    try:
        return json.loads(t)
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# the nested tree
# --------------------------------------------------------------------------- #
async def nested_analyze(root: str, task: str, model: str, budget=None, *,
                         fast_model: str = "", deep_cap: int = 8,
                         concurrency: int = 8, timeout: float = 120.0,
                         triage_threshold: int = 8,
                         only_files: Optional[List[str]] = None) -> List:
    """Build the evidence tree, run TRIAGE -> parallel DEEP -> SYNTHESIZE, and
    return auditor Findings (unverified -- the caller runs strict verification
    before any fix).

    MODEL TIERING. The FAN-OUTS -- triage (routing over summaries) and the deep
    per-file passes -- are cheap, bounded, single-file tasks; they go to the fast
    tier (`fast_model`, default config.router_model). The strong `model` is
    reserved for the SINGLE synthesis call, which is the adversarial gate that
    decides what gets edited and needs cross-file reasoning. This keeps the
    expensive model off the wide, throttle-prone fan-out and on the one call that
    warrants it -- and, since acompletion falls back across the chain, a missing
    fast model degrades to the strong one rather than failing."""
    from thinking.llm import acompletion
    from thinking.auditor import Finding, Signal
    if not model:
        return []
    # Fast tier for the fan-outs; fall back to the strong model if none configured.
    _fast = (fast_model or "").strip()
    if not _fast:
        try:
            from config import DEFAULT_CONFIG as _cfg
            _fast = (getattr(_cfg, "router_model", "") or "").strip() or model
        except Exception:
            _fast = model
    logger.info(f"nested analyze tiering: fan-out={_fast!r} · synthesis={model!r}")
    tree = _et.build_evidence_tree(root, task)
    # Build files (setup.py, Makefile, CMakeLists, meson.build) were EXCLUDED from
    # deep analysis -- so a build/compiler-flag bug (a "bad compiler option", a
    # dropped source, a wrong -D) was structurally undiscoverable, even when the
    # report named it. Include them, and put them FIRST: they're few and, when the
    # symptom is a build failure, they're the highest-signal file in the repo.
    _all = tree.get("files", [])
    _build = [f for f in _all if f["role"] == "build"]
    _src = [f for f in _all if f["role"] != "build"]
    files_meta = _build + _src
    if not files_meta:
        return []
    src_cache = _et._collect_files(os.path.abspath(root))
    # report keywords -> used to pull the enclosing units the report actually
    # names (e.g. "encode", "pretty", "indent") on top of the risky hotspots.
    _terms = sorted({w for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]{3,}",
                                           (task or "").lower())})

    async def _ask(sysmsg: str, usr: str, mdl: str = "",
                   label: str = "analyze") -> Optional[dict]:
        _m = mdl or model
        try:
            r = await asyncio.wait_for(acompletion(
                _m, [{"role": "system", "content": sysmsg},
                     {"role": "user", "content": usr}],
                temperature=0.0, max_tokens=700, budget=budget,
                phase="research"), timeout=timeout)
            j = _extract_json(r.choices[0].message.content or "")
            if j is None:
                # the call SUCCEEDED but the reply wasn't parseable JSON -- a real,
                # silent failure mode (the model rambled / fenced badly). Record it
                # so an empty analysis result is explained on disk, not a mystery.
                logger.warning(f"analyzer[{label}]: reply not parseable as JSON "
                               f"(model {_m}); treating as no findings.")
                _rec_analyze_error(label, _m, "unparseable-json",
                                   (r.choices[0].message.content or "")[:300])
            return j
        except Exception as e:
            # timeout, rate-limit exhaustion, transport error -- the agent produced
            # nothing. Surface WHICH agent and WHY (was debug-level and contextless,
            # so "0 findings" looked like a clean result instead of a failure).
            logger.warning(f"analyzer[{label}] failed (model {_m}): "
                           f"{type(e).__name__}: {e}")
            _rec_analyze_error(label, _m, type(e).__name__, str(e)[:300])
            return None

    # ---- LEVEL 1: TRIAGE (only when the repo is big enough to be worth it) ----
    picks: Dict[str, str] = {}
    # SCOPED mode: the caller (the cold-lane localizer) already narrowed to the
    # suspicious files deterministically. Deep-analyse EXACTLY those, one agent
    # each -- so the fan-out is `len(only_files)`, not a blind deep_cap=8. This is
    # the "run subagents only where it's actually worth looking" path.
    if only_files:
        want = {str(p).replace("\\", "/") for p in only_files}
        for f in files_meta:
            fp = f["path"].replace("\\", "/")
            if fp in want or any(fp.endswith(w) or w.endswith(fp) for w in want):
                picks[f["path"]] = "find the defect matching the reported symptom here"
        if picks:
            _ui("log_thought", f"Scoped deep analysis over {len(picks)} "
                f"pre-localised file(s) (no blind fan-out).")
    if not picks and only_files is None and len(files_meta) > triage_threshold:
        _ui("log_thought", f"Triage over {len(files_meta)} files (nested "
            f"analysis; picking the suspicious ones)…")
        sysmsg = ("You are a bug TRIAGE lead. Given a BUG REPORT and a FILE MAP "
                  "(roles, relevance, function names, risk-tag counts — no code), "
                  "pick the files MOST likely to contain the described defects. "
                  "Respond ONLY with JSON:\n"
                  '{"picks":[{"file":"<path>","focus":"<one line: which symptom / '
                  'what to look for here>"}]}\n'
                  f"Pick at most {deep_cap} files. Prefer source and build files.")
        usr = f"BUG REPORT:\n{task}\n\n{_render_file_map(tree)}"
        j = await _ask(sysmsg, usr, _fast, label="triage") or {}
        for p in (j.get("picks") or [])[:deep_cap]:
            fp = str(p.get("file", "")).strip().replace("\\", "/")
            if fp:
                picks[fp] = str(p.get("focus", "")).strip()[:200]
    if not picks and only_files is not None:
        # SCOPED mode but the pre-localised files aren't in the map -> nothing to do.
        # Do NOT fall back to a blind fan-out; the caller escalates (ask the user).
        logger.info("nested analyze: scoped file(s) not found in the map; "
                    "returning empty (no blind fan-out).")
        return []
    if not picks:
        # small repo, or triage produced nothing -> analyse the top kept files
        for f in files_meta[:deep_cap]:
            picks[f["path"]] = "find any defect matching the report"

    meta_by_path = {f["path"]: f for f in files_meta}

    # ---- LEVEL 2: DEEP ANALYSE (parallel, one file each) ----
    # Scale worker count to the actual pick count (scoped mode analyses exactly the
    # localised files), never more than the concurrency ceiling.
    sem = asyncio.Semaphore(max(1, min(concurrency, len(picks))))

    async def _deep(path: str, focus: str) -> List:
        f = meta_by_path.get(path)
        if not f:
            # triage may name a build file or a path variant
            f = next((m for m in files_meta
                      if m["path"].endswith(path) or path.endswith(m["path"])), None)
        if not f:
            return []
        async with sem:
            _ui("log_tool_call", "analyze", {"file": f["path"]})
            detail = _render_file_detail(f, src_cache.get(f["path"], ""), _terms)
            sysmsg = (
                "You are hunting a REGRESSION in ONE file. This code WORKED before "
                "someone introduced a defect that causes the reported SYMPTOMS. "
                "Your job is to find THAT defect — not to review code quality.\n"
                "Look specifically for a small, deliberate-looking BREAKAGE that "
                "matches a symptom:\n"
                "• an inverted condition — `==` vs `!=`, a missing or added `!`, "
                "`>` vs `<` (valid input rejected / invalid accepted)\n"
                "• an assignment in a condition — `if (x = y)` instead of `==`\n"
                "• a typo in a constant, compiler flag, or format string "
                "(e.g. -O03, a wrong PyArg format char, a tiny recursion limit)\n"
                "• a critical call commented out or removed — a missing "
                "insert/append, a missing Py_DECREF (leak), a dropped write\n"
                "• an off-by-one in a size/malloc/copy (buffer overrun, garbage "
                "bytes at the end)\n"
                "Report ONLY defects that would PRODUCE the described symptoms. "
                "Do NOT propose general hardening, extra NULL checks, or overflow "
                "guards the original code did not need — that is not the bug and "
                "editing it is harmful. Respond ONLY with JSON:\n"
                '{"findings":[{"line":<int>,"defect":"<one line>",'
                '"fix":"<one line: the minimal change>","confidence":"high|med|low"}]}\n'
                "Cite real line numbers shown. If you see no symptom-causing defect, "
                '{"findings":[]}. Do not invent code you cannot see.')
            usr = f"BUG REPORT:\n{task}\n\nFOCUS: {focus}\n\n{detail}"
            j = await _ask(sysmsg, usr, _fast, label=f"deep:{f['path']}") or {}
            out = []
            for d in (j.get("findings") or []):
                try:
                    ln = int(d.get("line") or 0)
                except Exception:
                    ln = 0
                out.append({"file": f["path"], "line": ln,
                            "defect": str(d.get("defect", ""))[:200],
                            "fix": str(d.get("fix", ""))[:200],
                            "confidence": str(d.get("confidence", "low")).lower()})
            _ui("log_tool_result", "analyze",
                f"{f['path']}: {len(out)} candidate(s)")
            return out

    # return_exceptions: one worker raising must not abort the whole scoped
    # analysis (and with it the cold loop's subagent stage) — drop the failed
    # file and keep the rest, mirroring the fixer's fan-out.
    groups = await asyncio.gather(*[_deep(p, foc) for p, foc in picks.items()],
                                  return_exceptions=True)
    raw = [d for g in groups if isinstance(g, list) for d in g]
    if not raw:
        return []

    # ---- LEVEL 3: SYNTHESIZE (merge, cross-tie, drop dups/weak) ----
    _ui("log_thought", f"Synthesising + verifying {len(raw)} candidate(s)…")
    # SYNTHESIS *is* the verification gate (one call, not a second per-finding
    # fan-out that a low RPM would throttle to death). It is adversarial: default
    # to dropping, keep only what is clearly a real, fixable defect.
    sysmsg = ("You are the lead reviewer AND the last line of defence before code "
              "is edited. Merge these per-file candidate defects and KEEP ONLY the "
              "ones that are a REGRESSION causing a REPORTED symptom. "
              "DEFAULT TO DROPPING. In particular, DROP any finding that is "
              "general hardening rather than the actual bug: added NULL checks, "
              "integer-overflow guards, bounds checks, defensive refactors — if it "
              "is 'the original could be made safer' and NOT 'this line was broken "
              "and causes symptom X', it is NOISE, remove it. Also drop duplicates, "
              "style nitpicks, and speculative 'might be' claims. Editing correct "
              "code is worse than missing a bug. Prefer findings that map to a "
              "specific symptom in the report (a crash, wrong output, a leak, "
              "garbage bytes, a build failure). Tie together any that are the same "
              "bug across files. Respond ONLY with JSON:\n"
              '{"findings":[{"file":"<path>","line":<int>,"defect":"<one line>",'
              '"fix":"<one line>","confidence":"high|med|low"}]}\n'
              "Set confidence honestly; if unsure, drop it rather than mark low.")
    usr = (f"BUG REPORT:\n{task}\n\nCANDIDATES (json):\n"
           + json.dumps(raw, ensure_ascii=False)[:6000])
    j = await _ask(sysmsg, usr, model, label="synthesize")   # strong tier: the gate
    # Distinguish a DELIBERATE empty verdict from a FAILED call. The gate is
    # adversarial ("default to dropping … editing correct code is worse than
    # missing a bug"), so `{"findings": []}` means it judged every candidate to be
    # noise — HONOR that (return nothing) instead of resurrecting all raw,
    # unverified candidates. Only fall back to raw when the call itself failed or
    # was unparseable (j is None / not a dict / no findings list).
    if isinstance(j, dict) and isinstance(j.get("findings"), list):
        final = j["findings"]
    else:
        final = raw            # synthesis call failed -> keep raw candidates

    _score = {"high": 6.0, "med": 4.0, "medium": 4.0, "low": 2.0}
    findings = []
    for d in final:
        path = str(d.get("file", "")).replace("\\", "/")
        try:
            ln = int(d.get("line") or 0)
        except Exception:
            ln = 0
        why = str(d.get("defect", "")).strip()[:200]
        if not path or not why:
            continue
        conf = str(d.get("confidence", "low")).lower()
        findings.append(Finding(
            file=path, line=ln, title=why,
            signals=[Signal("analyze", path, ln, why, "nested-analysis")],
            score=_score.get(conf, 3.0),
            enrichment=f"proposed fix: {str(d.get('fix',''))[:200]}"))
    logger.info(f"nested analyze: {len(findings)} finding(s) from "
                f"{len(picks)} deep agent(s).")
    return findings
