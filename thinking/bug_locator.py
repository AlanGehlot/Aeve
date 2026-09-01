"""
bug_locator.py — Aeve-native wiring of the structural retriever + LLM verifier.

Pipeline (all on the user's machine, one model provider):

  TRANSLATE   one cheap model call turns the symptom into the fuzzy signature
              {domain_keywords, target_variables, target_operators}. The model is
              the translator, not the judge.
  RETRIEVE    fuzzy_logic_search ranks the repo structurally (ripgrep prefilter ->
              tree-sitter chunks -> IDF/BM25 + operator/variable/proximity + MMR +
              optional cross-encoder). No model. 10k files -> ~15 blocks.
  VERIFY      ONE batched model call reads the shortlist with the symptom as the
              oracle and returns line-level bug locations. This catches the
              value-swap / wrong-index / inverted-branch bugs the structural rank
              cannot ("Bucket C"), because correctness is a semantic judgment.

Why one call, not a fan-out: the stable prefix (verify system prompt + the
candidate blocks) is prompt-cached by Aeve's cache_manager per provider, so the
cost is dominated by cached-read tokens, not fresh input. Fewer turns would not
help; caching a big stable prefix does.

Public API:
  await locate_bug(root, task, model, budget=..., only_integrations=..., ...)
      -> {"findings":[{file,name,line,confidence,reason}], "candidates":[...],
          "signature":{...}}
  await translate_to_signature(task, model, budget=...) -> signature dict

Both degrade safely: a flaky translate falls back to keyword extraction; an
offline/failed verify returns the structural ranking as findings so the lane
never hard-fails.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from typing import Dict, List, Optional

#: Hard ceilings so a slow/stalled provider can never wedge a find_bug call. Each
#: internal model call is time-boxed; on timeout the stage degrades (translate ->
#: keyword fallback, verify -> structural ranking) instead of hanging the run.
_TRANSLATE_TIMEOUT = float(os.environ.get("AEVE_LOCATE_TRANSLATE_TIMEOUT", "45"))
_VERIFY_TIMEOUT = float(os.environ.get("AEVE_LOCATE_VERIFY_TIMEOUT", "90"))

# fuzzy_logic_search.py and verify_candidates.py live at the Aeve project root.
try:
    from fuzzy_logic_search import fuzzy_logic_search
except ModuleNotFoundError:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from fuzzy_logic_search import fuzzy_logic_search

try:
    from verify_candidates import build_prompt, _SYS as _VERIFY_SYS, _parse
except ModuleNotFoundError:
    # Fallback if verify_candidates is missing
    _VERIFY_SYS = "You are a code verifier. Select the most likely buggy function. Output a JSON array of objects, e.g. [{\"id\": 1, \"reason\": \"...\"}]."
    def build_prompt(s, c): return "Symptom: " + s + "\nCandidates: " + str(c)
    def _parse(r):
        import json, re
        m = re.search(r'\[.*?\]', r, re.S)
        if m:
            try: return json.loads(m.group(0))
            except: pass
        return [{"id": 1}]

try:
    from memory.logger import get_logger
    logger = get_logger(__name__)
except Exception:                                # standalone use outside the app
    import logging
    logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# TRANSLATE — symptom -> fuzzy signature (one cheap model call)
# --------------------------------------------------------------------------- #
_SIG_SYS = (
    "You convert a bug report into a STRUCTURAL search signature for a code "
    "locator. You do NOT guess the fix or judge correctness. Output ONLY JSON:\n"
    '{"domain_keywords":["..."],   // domain/topic words the buggy area\'s code or '
    'folder would contain (e.g. "ratio","session","transmission"). Include the '
    "integration/product name if the report names one.\n"
    '"target_variables":["..."],   // concrete identifiers, field names, dict keys, '
    "or API names the buggy code literally uses. Prefer specific names "
    '("native_templow","temperatureMax","upload_speed") over generic ones.\n'
    '"target_operators":["..."]}   // the operator/comparison SHAPES the bug would '
    "involve, from this vocabulary only: "
    '"is None","is not None","==","!=","<",">","<=",">=","-","+","*","/","in",'
    '"not in","not","return True","return False","for". Pick the few that fit the '
    "described fault (a swap/inversion -> ==,!=,return True/False; a bad number -> "
    "*,/,-; an off-by-one -> for,-,+,<).\n"
    "Give 4-12 domain_keywords, 6-14 target_variables, 3-6 target_operators. No "
    "prose outside the JSON.")

_OP_VOCAB = {"is None", "is not None", "==", "!=", "<", ">", "<=", ">=", "-", "+",
             "*", "/", "in", "not in", "not", "return True", "return False", "for"}

_STOP = {"the", "a", "an", "is", "are", "was", "it", "its", "to", "of", "and",
         "or", "in", "on", "for", "with", "that", "this", "when", "my", "shows",
         "bug", "fix", "issue", "problem", "error", "wrong", "value", "like"}


def _fallback_signature(task: str) -> Dict:
    import re
    words = []
    for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", task or ""):
        wl = w.lower()
        if wl not in _STOP and wl not in words:
            words.append(wl)
    return {"domain_keywords": words[:12], "target_variables": words[:14],
            "target_operators": ["==", "!=", "-", "<", ">"]}


async def translate_to_signature(task: str, model: str, budget=None) -> Dict:
    """symptom -> {domain_keywords, target_variables, target_operators}. Cheap
    classification — run it on a fast tier. Time-boxed; a slow provider degrades
    to keyword extraction rather than stalling."""
    fallback = _fallback_signature(task)
    if not model:
        return fallback
    try:
        from thinking.llm import acompletion
        r = await asyncio.wait_for(acompletion(
            model,
            [{"role": "system", "content": _SIG_SYS},
             {"role": "user", "content": f"BUG REPORT:\n{(task or '')[:4000]}"}],
            temperature=0.0, max_tokens=400, budget=budget, phase="research"),
            timeout=_TRANSLATE_TIMEOUT)
        txt = (r.choices[0].message.content or "").strip()
        s, e = txt.find("{"), txt.rfind("}")
        obj = json.loads(txt[s:e + 1]) if s >= 0 and e > s else {}
        dk = [str(x).strip() for x in (obj.get("domain_keywords") or []) if str(x).strip()]
        tv = [str(x).strip() for x in (obj.get("target_variables") or []) if str(x).strip()]
        ops = [str(x).strip() for x in (obj.get("target_operators") or []) if str(x).strip()]
        ops = [o for o in ops if o in _OP_VOCAB] or fallback["target_operators"]
        if not dk and not tv:
            return fallback
        logger.info("bug_locator: signature -> %d kw / %d var / %d op",
                    len(dk), len(tv), len(ops))
        return {"domain_keywords": dk or fallback["domain_keywords"],
                "target_variables": tv or fallback["target_variables"],
                "target_operators": ops}
    except Exception as ex:
        logger.warning("bug_locator: translate failed (%s); keyword fallback.", ex)
        return fallback


# --------------------------------------------------------------------------- #
# VERIFY — LLM reads the shortlist, symptom as oracle (one batched call)
# --------------------------------------------------------------------------- #
async def _verify(task: str, candidates: List[Dict], model: str, budget=None,
                  max_blocks: int = 15, max_lines: int = 40) -> List[Dict]:
    """Returns findings with authoritative file/name/line grafted from the
    candidate the model cited (guards against the model mangling a path)."""
    prompt = build_prompt(task, candidates, max_blocks=max_blocks, max_lines=max_lines)
    try:
        from thinking.llm import acompletion
        r = await asyncio.wait_for(acompletion(
            model,
            [{"role": "system", "content": _VERIFY_SYS},      # stable, cache-friendly
             {"role": "user", "content": prompt}],            # candidates + symptom
            temperature=0.0, max_tokens=700, budget=budget, phase="research"),
            timeout=_VERIFY_TIMEOUT)
        raw = r.choices[0].message.content or ""
    except Exception as ex:
        logger.warning("bug_locator: verify call failed (%s); returning "
                       "structural ranking.", ex)
        return []
    findings = _parse(raw)
    out = []
    for f in findings:
        i = f.get("id")
        b = candidates[i - 1] if isinstance(i, int) and 1 <= i <= len(candidates) else None
        out.append({
            "file": (b or f).get("file", f.get("file", "?")),
            "name": (b or {}).get("name", f.get("name", "")),
            "line": f.get("line", (b or {}).get("line")),
            "block_lines": [b["line"], b["end_line"]] if b else None,
            "confidence": f.get("confidence"),
            "reason": f.get("reason", ""),
        })
    return out


# --------------------------------------------------------------------------- #
# TOP LEVEL — translate -> retrieve -> verify
# --------------------------------------------------------------------------- #
def _default_rerank_cache() -> Optional[str]:
    """The app ships the FlashRank model at <aeve_root>/models/flashrank. Use it
    if present; otherwise None (the cross-encoder rerank self-disables offline)."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    d = os.path.join(root, "models", "flashrank")
    return d if os.path.isdir(d) else None


async def locate_bug(root: str, task: str, model: str, budget=None,
                     translate_model: Optional[str] = None,
                     only_integrations: Optional[List[str]] = None,
                     hints: Optional[List[str]] = None,
                     retrieve_top: int = 15, file_cap: int = 40, max_lines: int = 40,
                     rerank: bool = False, rerank_cache_dir: Optional[str] = None,
                     signature: Optional[Dict] = None) -> Dict:
    """One entry point. `model` runs the verify (needs reasoning); `translate_model`
    runs the cheap signature step (defaults to `model`, but pass a fast tier). Pass
    `signature` to skip translate (tests); `hints` to seed the signature;
    `only_integrations` (installed integrations, or the folder a traceback names) to
    collapse cross-integration drowning. `rerank` (FlashRank cross-encoder) is OFF by
    default — it adds load + inference latency for a marginal gain and is best left
    opt-in on fast providers."""
    sig = signature or await translate_to_signature(task, translate_model or model, budget)
    # ALWAYS seed with the raw symptom keywords too. The model's hints can skew the
    # signature toward where IT thinks the bug is (e.g. the coordinator's update())
    # and bury the actual site (a SENSOR_TYPES table); folding in the plain
    # task words keeps the real file in the shortlist for the verifier to pick.
    raw_kw = _fallback_signature(task)["domain_keywords"]
    seed = list(hints or []) + raw_kw
    merged_kw = list(dict.fromkeys(list(sig["domain_keywords"]) + seed))
    merged_var = list(dict.fromkeys(list(sig["target_variables"]) + seed))
    sig = {**sig, "domain_keywords": merged_kw, "target_variables": merged_var}
    if rerank and rerank_cache_dir is None:
        rerank_cache_dir = _default_rerank_cache()
    cands = fuzzy_logic_search(
        root, sig["domain_keywords"], sig["target_variables"], sig["target_operators"],
        top_k=retrieve_top, file_cap=file_cap, query_text=task,
        only_integrations=only_integrations, rerank=rerank,
        rerank_cache_dir=rerank_cache_dir)
    if not cands:
        return {"findings": [], "candidates": [], "signature": sig}
    findings = await _verify(task, cands, model, budget,
                             max_blocks=retrieve_top, max_lines=max_lines)
    if not findings:                                 # verify offline/failed -> structural
        findings = [{"file": b["file"], "name": b["name"], "line": b["line"],
                     "block_lines": [b["line"], b["end_line"]],
                     "confidence": None, "reason": "structural match (verify unavailable)"}
                    for b in cands[:3]]
    return {"findings": findings, "candidates": cands, "signature": sig}


# --------------------------------------------------------------------------- #
# FAN-OUT MODE — nested subagents: one locate per candidate, one fix per hit
# --------------------------------------------------------------------------- #
# Philosophy (per user): DO NOT over-verify, do NOT be paranoid, do NOT inspect
# external libraries — decide fast and move on. Speed over ceremony.
_LOCATE_SYS = (
    "You are a FAST bug locator. You see a bug SYMPTOM and ONE code block. Decide "
    "QUICKLY whether THIS block contains the defect that causes the symptom. Do not "
    "inspect external libraries, do not hedge, do not over-verify — if the defect is "
    "visible, report it; otherwise move on. Respond ONLY JSON: "
    '{"bug": true|false, "sites": [{"line": N, "why": "expected X but code does Y"}]}. '
    "At most 2 sites. Empty sites when bug is false.")
_FIX_SYS = (
    "You are a FAST code fixer. Given a code block and the identified defect, produce "
    "the MINIMAL edit that fixes it — no refactor, no new comments, no extra changes. "
    'Respond ONLY JSON: {"search": "<exact snippet to replace, verbatim from the '
    'block>", "replace": "<fixed snippet>", "note": "<one line>"}.')


def _usage(resp):
    u = getattr(resp, "usage", None)
    return (int(getattr(u, "prompt_tokens", 0) or 0),
            int(getattr(u, "completion_tokens", 0) or 0))


async def _locate_one(task, b, model, budget, sem, tok):
    """One locate subagent for a single candidate block. Returns confirmed sites."""
    block = (f"SYMPTOM:\n{task.strip()}\n\nCODE BLOCK — {b['file']} :: {b['name']} "
             f"(lines {b['line']}-{b['end_line']}):\n" +
             "\n".join(f"{b['line']+i:>5} | {ln}"
                       for i, ln in enumerate(b['raw'].splitlines()[:60])))
    try:
        from thinking.llm import acompletion
        async with sem:
            r = await asyncio.wait_for(acompletion(
                model, [{"role": "system", "content": _LOCATE_SYS},
                        {"role": "user", "content": block}],
                temperature=0.0, max_tokens=250, budget=budget, phase="research"),
                timeout=_VERIFY_TIMEOUT)
        pi, po = _usage(r); tok["in"] += pi; tok["out"] += po; tok["calls"] += 1
        obj = json.loads(re.search(r"\{.*\}", (r.choices[0].message.content or ""),
                                   re.S).group(0))
    except Exception:
        return []
    if not obj.get("bug"):
        return []
    return [{"file": b["file"], "name": b["name"], "block": b,
             "line": s.get("line", b["line"]), "why": s.get("why", "")}
            for s in (obj.get("sites") or [])[:2]]


async def _fix_one(task, site, model, budget, sem, tok):
    """One fix subagent for a confirmed site. Returns the proposed search/replace."""
    b = site["block"]
    block = (f"DEFECT: {site['why']}\n\nCODE BLOCK — {b['file']} :: {b['name']}:\n"
             + "\n".join(b['raw'].splitlines()[:60]))
    try:
        from thinking.llm import acompletion
        async with sem:
            r = await asyncio.wait_for(acompletion(
                model, [{"role": "system", "content": _FIX_SYS},
                        {"role": "user", "content": block}],
                temperature=0.0, max_tokens=400, budget=budget, phase="research"),
                timeout=_VERIFY_TIMEOUT)
        pi, po = _usage(r); tok["in"] += pi; tok["out"] += po; tok["calls"] += 1
        obj = json.loads(re.search(r"\{.*\}", (r.choices[0].message.content or ""),
                                   re.S).group(0))
        return {**site, "fix": {"search": obj.get("search", ""),
                                "replace": obj.get("replace", ""),
                                "note": obj.get("note", "")}}
    except Exception:
        return {**site, "fix": None}


async def locate_bug_fanout(root, task, model, budget=None, translate_model=None,
                            hints=None, only_integrations=None, retrieve_top=8,
                            file_cap=40, concurrency=6):
    """Nested-subagent flow (fast, no over-verify):
        retrieve -> [locate subagent per candidate] -> [fix subagent per confirmed]
    Returns {"findings":[{file,name,line,why,fix}], "candidates":[...],
             "tokens":{"calls":N,"in":X,"out":Y}}.  `tokens` is the whole cost so you
    can compare it against the single batched call."""
    tok = {"calls": 0, "in": 0, "out": 0}
    sig = await translate_to_signature(task, translate_model or model, budget)
    raw_kw = _fallback_signature(task)["domain_keywords"]
    seed = list(hints or []) + raw_kw
    sig = {**sig,
           "domain_keywords": list(dict.fromkeys(list(sig["domain_keywords"]) + seed)),
           "target_variables": list(dict.fromkeys(list(sig["target_variables"]) + seed))}
    cands = fuzzy_logic_search(
        root, sig["domain_keywords"], sig["target_variables"], sig["target_operators"],
        top_k=retrieve_top, file_cap=file_cap, query_text=task,
        only_integrations=only_integrations, rerank=False)
    if not cands:
        return {"findings": [], "candidates": [], "tokens": tok, "signature": sig}
    sem = asyncio.Semaphore(concurrency)
    # LEVEL 1: one locate subagent per candidate (parallel)
    site_lists = await asyncio.gather(
        *[_locate_one(task, b, model, budget, sem, tok) for b in cands],
        return_exceptions=True)
    sites = [s for lst in site_lists if isinstance(lst, list) for s in lst]
    if not sites:
        return {"findings": [], "candidates": cands, "tokens": tok, "signature": sig}
    # LEVEL 2: one fix subagent per confirmed site (parallel, nested)
    fixed = await asyncio.gather(
        *[_fix_one(task, s, model, budget, sem, tok) for s in sites],
        return_exceptions=True)
    findings = [{"file": f["file"], "name": f["name"], "line": f["line"],
                 "why": f["why"], "fix": f.get("fix")}
                for f in fixed if isinstance(f, dict)]
    return {"findings": findings, "candidates": cands, "tokens": tok, "signature": sig}
