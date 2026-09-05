"""
localize.py — the COLD LANE (no git baseline).

When there is no reference to diff against, we cannot *prove* a regression the way
canonical_diff does. What we CAN do is what the machine is actually good at:
find the code the symptom is about, hand a model that region with real context,
and let it decide. Detection stays a RETRIEVAL problem (deterministic, cheap); the
verdict stays the LLM's (it has the world knowledge a rule engine never will).

Flow  (audit_and_fix Lane 2 calls localize_symptom then fix_localized):

  1. TRANSLATE  one cheap model call turns the bug report's symptom into
                (a) a neutral one-line canonical description and
                (b) up to ~8 identifier / API HINTS likely involved.
                The model is the *translator*, not the judge.

  2. TARGET     prefilter the repo to the files those hints actually appear in
                (no parse — a substring sweep), so a 100k-file mono-repo never
                gets canonicalised whole.

  3. RANK       canonicalise only the targeted files to FUNCTION-level canonical-IR
                and rank each function against the translated query. Default is a
                lexical rank over the name-erased IR + raw tokens, biased hard by
                the hints (rename/casing-robust because the IR erased the names).
                A SEMANTIC vector rank over the real function source (config
                cold_vector_localize, ON by default; self-disables with no embedder)
                fuses in via RRF — this is the DOMAIN localizer.

  4. PACKAGE    for each top function, assemble the enclosing region PLUS its
                dependents (callers and repo-defined callees via the repo graph),
                so the fixer sees interlinked-file context, not a keyhole.

  5. FIX        ONE guarded model pass per site: "here is the report and this
                suspicious region — fix the described defect, or reply NONE."
                The NONE opt-out is the guard against editing correct code, and
                every edit goes through aeve_edit's syntax gate.

No JSON-contract detour, no fixed agent fan-out. The localizer feeds the fixer;
the fixer's single pass is the judge.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Dict, List, Optional, Tuple

from memory.logger import get_logger

logger = get_logger(__name__)


def _ui(method: str, *args) -> None:
    try:
        from memory.ui_stream import stream_logger as _sl
        getattr(_sl, method)(*args)
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# 1. TRANSLATE — symptom -> canonical query + identifier hints (one cheap call)
# --------------------------------------------------------------------------- #
_TRANSLATE_SYS = (
    "You translate a bug report into a machine-searchable form. You do NOT guess "
    "the fix and you do NOT judge whether code is correct. Output ONLY JSON:\n"
    '{"canonical":"<one neutral line describing the FAULTY behaviour in plain '
    'subject-verb-object terms, e.g. \'discount is computed as price times a '
    'wrong constant\'>",'
    '"hints":["<identifier, function, API, or domain word likely in the relevant '
    'code>", "..."]}\n'
    "Give 3-8 hints. Prefer concrete names the code would literally contain "
    "(function names, field names, API calls) over generic words. If the report "
    "already names a function or file, include it. No prose outside the JSON.")


async def translate_symptom(task: str, model: str, budget=None) -> Dict:
    """Return {"canonical": str, "hints": [str]}. Degrades to keyword extraction
    from the task itself if the model call fails, so localization never hard-fails
    on a flaky provider."""
    from thinking.llm import acompletion
    fallback = {"canonical": (task or "").strip()[:200],
                "hints": sorted(_keywords(task))[:8]}
    if not model:
        return fallback
    try:
        r = await acompletion(
            model,
            [{"role": "system", "content": _TRANSLATE_SYS},
             {"role": "user", "content": f"BUG REPORT:\n{(task or '')[:4000]}"}],
            temperature=0.0, max_tokens=300, budget=budget, phase="research")
        txt = (r.choices[0].message.content or "").strip()
        s, e = txt.find("{"), txt.rfind("}")
        obj = json.loads(txt[s:e + 1]) if s >= 0 and e > s else {}
        can = str(obj.get("canonical", "") or "").strip()
        hints = [str(h).strip() for h in (obj.get("hints") or [])
                 if str(h).strip()]
        if not can and not hints:
            return fallback
        logger.info(f"localize: symptom -> {len(hints)} hint(s): "
                    f"{', '.join(hints[:8])}")
        return {"canonical": can or fallback["canonical"], "hints": hints[:8]}
    except Exception as ex:
        logger.warning(f"localize: symptom translation failed ({ex}); "
                       f"using keyword fallback.")
        return fallback


_STOP = {"the", "a", "an", "is", "are", "was", "were", "it", "its", "to", "of",
         "and", "or", "in", "on", "for", "with", "that", "this", "when", "then",
         "but", "not", "no", "be", "as", "at", "by", "if", "so", "we", "i", "my",
         "should", "would", "bug", "fix", "issue", "problem", "error", "wrong",
         "code", "file", "function", "returns", "return", "value", "gives", "get"}


def _keywords(text: str) -> set:
    out = set()
    for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", text or ""):
        wl = w.lower()
        if wl not in _STOP:
            out.add(wl)
    return out


# --------------------------------------------------------------------------- #
# tunables + shared helpers for the RANK / PACKAGE / FIX stages below
# --------------------------------------------------------------------------- #
#: Vector (semantic) rank budget. Embedding is a BLOCKING CPU call to the code
#: embedder — Ollama/jina on a laptop does ~one function/second — so the per-run
#: embed is bounded two ways: never embed more than _VECTOR_MAX functions (over
#: that, rank the lexical top-N), and never let a slow/stalled embedder hang the
#: run (time-boxed to _VECTOR_TIMEOUT in a worker thread, then fall back to
#: lexical). Both env-overridable. Reusing the launch-built semantic cache
#: (plan #2) is what ultimately lifts this ceiling and gives whole-corpus recall.
_VECTOR_MAX = 120
_VECTOR_TIMEOUT = 90.0


def _vec_budget():
    import os as _o
    n, t = _VECTOR_MAX, _VECTOR_TIMEOUT
    try:
        n = max(16, int(_o.environ.get("AEVE_COLD_VECTOR_MAX") or n))
    except Exception:
        pass
    try:
        t = max(1.0, float(_o.environ.get("AEVE_COLD_VECTOR_TIMEOUT") or t))
    except Exception:
        pass
    return n, t
#: Char budget for a localize finding's packaged enrichment (the sniper window).
#: ~9k chars ≈ 200 numbered lines PLUS the callers/callees wiring — sized so the
#: dependency context (the point of PACKAGE) is never what truncation drops.
_ENRICH_MAX = 9000
#: A `  204| ` line-number prefix as emitted by _numbered(). Stripped from a model's
#: SEARCH/REPLACE before patching: shown numbered regions invite the model to copy
#: the prefix, which then never matches the real (unnumbered) file.
_LN_PREFIX_RE = re.compile(r"^ *\d+\| ?", re.M)


def _strip_ln_prefixes(text: str) -> str:
    return _LN_PREFIX_RE.sub("", text or "")


def _l2norm_rows(mat):
    """Row-wise L2 normalization (zero rows left as zero). We normalize ourselves
    rather than trust encode(normalize_embeddings=True): the Ollama / llama.cpp
    embedders swallow that kwarg, so a raw dot product would be magnitude-biased."""
    import numpy as np
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return mat / norms


#: Char budget for the sniper-window fix prompt (fix_bugs_multiagent). Bounds a
#: file with many scattered bugs; a normal cluster of a few functions is far under.
_FIX_WINDOW_MAX_CHARS = 10000


def _enclosing_span(units, line: int):
    """Smallest function span (line, end_line) that contains `line`, or None."""
    best = None
    for u in units:
        try:
            lo, hi = int(u["line"]), int(u["end_line"])
        except Exception:
            continue
        if lo <= line <= hi and (best is None or (hi - lo) < (best[1] - best[0])):
            best = (lo, hi)
    return best


def _bug_windows(rel: str, lines: List[str], units: List[Dict], bugs: List,
                 radius: int = 6, budget: int = _FIX_WINDOW_MAX_CHARS):
    """Numbered SNIPER WINDOWS for a file's confirmed bugs: the enclosing function of
    each (or a ±radius fallback), deduped when bugs share a function, bounded by
    `budget`. Returns (blocks, bugs_included) — this is the batching that lets ONE
    agent fix several bugs in a file WITHOUT shipping the whole file. Numbered by real
    line so the model reads true positions; the fixer snaps SEARCH to the file anyway."""
    spans = []
    for b in bugs:
        L = int(getattr(b, "_cold", {}).get("line") or 0)
        span = _enclosing_span(units, L) or (max(1, L - radius),
                                             min(len(lines) or 1, L + radius))
        spans.append((span, b, L))
    spans.sort(key=lambda s: (s[0][0], s[0][1]))
    blocks, used, covered, total = [], [], [], 0
    for (lo, hi), b, L in spans:
        if any(clo <= L <= chi for clo, chi in covered):
            used.append(b)                       # same window as an earlier bug
            continue
        hi = min(hi, len(lines))
        body = "\n".join(f"{i:>5}| {lines[i-1]}" for i in range(lo, hi + 1))
        if blocks and total + len(body) > budget:
            break                                # budget hit; the rest defer
        blocks.append(f"--- {rel} lines {lo}-{hi} ---\n{body}")
        covered.append((lo, hi))
        used.append(b)
        total += len(body)
    return blocks, used


# --------------------------------------------------------------------------- #
# 3. RANK — lexical over canonical-IR (default) + optional vector booster
# --------------------------------------------------------------------------- #
def _rank_lexical(units: List[Dict], query: str, hints: List[str]) -> List[Tuple[int, float]]:
    """(index, score) descending. Hints matched in a function's NAME or body are
    the dominant term (the LLM's hints are real names in the code); canonical +
    query tokens corroborate. Set-overlap, so a huge function can't win by mass."""
    from thinking.canonical_diff import _ident_tokens
    q_tokens = _ident_tokens(query)
    h_tokens = set()
    for h in hints:
        h_tokens |= _ident_tokens(h)
    out: List[Tuple[int, float]] = []
    for i, u in enumerate(units):
        name_tok = _ident_tokens(u["name"])
        body_tok = _ident_tokens(u["raw"])
        canon_tok = _ident_tokens(u["canon"])
        # hint in the function NAME is the strongest localizer
        name_hit = len(h_tokens & name_tok)
        body_hit = len(h_tokens & body_tok)
        q_hit = len((q_tokens - h_tokens) & (body_tok | canon_tok))
        score = 5.0 * name_hit + 2.0 * body_hit + 1.0 * q_hit
        if score > 0:
            out.append((i, score))
    out.sort(key=lambda x: (-x[1], units[x[0]]["file"], units[x[0]]["line"]))
    return out


def _rank_vector(units: List[Dict], query: str) -> Optional[List[int]]:
    """Optional SEMANTIC rank: embed each function's REAL SOURCE (name + signature +
    body) and the translated query with the code embedder, then cosine-rank. Returns
    indices best-first (into the passed `units`), or None when the embedder is
    unavailable (the common/consumer case). OFF unless config.cold_vector_localize.

    Routed through thinking.semantic_index — the CODE-embedder subsystem — NOT
    memory.semantic_prefilter: semantic_index.available() is backend-aware (an
    ollama/ or llamacpp/ code_embedder needs no sentence_transformers), and its
    _get_model() applies jina's transformers-compat shim and keeps a cache separate
    from memory's tier models. We embed `raw`, not `canon`: the name-erased IR
    deletes exactly the identifiers a code embedder derives its meaning from."""
    try:
        from config import DEFAULT_CONFIG as cfg
        if not bool(getattr(cfg, "cold_vector_localize", False)):
            return None
        from thinking import semantic_index as si
        if not si.available():
            return None
        import numpy as np
        model = si._get_model()
        docs = []
        for u in units:
            first = (u["raw"].splitlines() or [""])[0].strip()   # signature line
            docs.append(f"{u['name']} {first}\n{u['raw']}"[:2000])
        # normalize ourselves (encode's normalize kwarg is a no-op on the Ollama /
        # llama.cpp backends), so `mat @ qv` is a true cosine, not magnitude-biased.
        mat = _l2norm_rows(np.asarray(model.encode(docs), dtype=np.float32))
        qv = np.asarray(model.encode([query])[0], dtype=np.float32)
        qv = qv / (float(np.linalg.norm(qv)) or 1.0)
        sims = mat @ qv
        order = list(np.argsort(-sims))
        logger.info(f"localize: vector rank over {len(units)} function(s) "
                    f"(semantic domain rank, real-source embeddings).")
        return [int(i) for i in order]
    except Exception as ex:
        logger.debug(f"localize: vector rank unavailable ({ex}); lexical only.")
        return None


def _fuse_ranks(lexical: List[Tuple[int, float]],
                vector: Optional[List[int]], k: int = 60) -> List[int]:
    """Reciprocal-rank fusion of the lexical and (optional) vector orderings —
    the same RRF memory uses to fuse FTS5 with embeddings. Lexical alone when the
    vector booster is off."""
    lex_order = [i for i, _ in lexical]
    if not vector:
        return lex_order
    score: Dict[int, float] = {}
    for rank, i in enumerate(lex_order):
        score[i] = score.get(i, 0.0) + 1.0 / (k + rank)
    for rank, i in enumerate(vector):
        score[i] = score.get(i, 0.0) + 1.0 / (k + rank)
    return sorted(score, key=lambda i: -score[i])


# --------------------------------------------------------------------------- #
# 4. PACKAGE — enclosing region + dependents (callers / repo-defined callees)
# --------------------------------------------------------------------------- #
def _numbered(raw: str, start_line: int, cap: int = 260) -> str:
    lines = raw.splitlines()
    if len(lines) > cap:
        lines = lines[:cap] + [f"... (+{len(lines) - cap} more lines)"]
    return "\n".join(f"{start_line + i:>5}| {ln}" for i, ln in enumerate(lines))


def _package_context(rg, files: Dict[str, str], unit: Dict) -> str:
    """The fixer's evidence: the suspicious function, its callers (who depends on
    it — the interlinked-file blast radius), and the repo-defined callees it uses.
    A weak model editing across files needs to SEE the wiring, not infer it.

    E1 — the CALLERS/CALLS wiring is the whole point of PACKAGE, so it is budgeted to
    ALWAYS survive: a large function body is truncated first, the dependents kept, and
    the total held under _ENRICH_MAX so fix_localized's slice can't silently drop the
    wiring (previously enrichment[:6000] cut inside a >150-line body and dropped it)."""
    name = unit["name"]
    deps = ""
    if rg is not None:
        try:
            from aeve_flow.repo_graph import find_references, defined_in
            dep_parts: List[str] = []
            refs = find_references(rg, name, max_sites=8)
            callers = [r.loc() for r in refs if r.loc() and not r.loc().startswith(
                f"{unit['file']}:")]
            if callers:
                dep_parts.append("\nCALLERS / USES (dependent sites — a change here "
                                 "ripples to):\n  " + "\n  ".join(callers[:8]))
            # repo-defined callees referenced in the body -> show where they live
            callee_names = set(re.findall(r"([A-Za-z_][A-Za-z0-9_]*)\s*\(", unit["raw"]))
            callee_names.discard(name)
            seen = []
            for cn in sorted(callee_names):
                if len(seen) >= 6:
                    break
                defs = defined_in(rg, cn)
                if defs:
                    where = defs[0]
                    seen.append(f"{cn} -> {where.get('file')}:{where.get('line')}")
            if seen:
                dep_parts.append("\nCALLS (repo-defined; check these agree with the "
                                 "fix):\n  " + "\n  ".join(seen))
            deps = "".join(dep_parts)
        except Exception as ex:
            logger.debug(f"localize: dependent packaging skipped for {name}: {ex}")
    header = (f"SUSPECT FUNCTION `{unit['name']}` in {unit['file']} "
              f"(lines {unit['line']}-{unit['end_line']}):\n")
    body = _numbered(unit["raw"], unit["line"])
    body_budget = max(2000, _ENRICH_MAX - len(header) - len(deps) - 80)
    if len(body) > body_budget:
        body = (body[:body_budget].rstrip()
                + "\n      | ... (function body truncated; the WHOLE function is the "
                  "suspect region)")
    return header + body + deps


# --------------------------------------------------------------------------- #
# localize_symptom — the cold-lane locator (returns auditor.Finding objects)
# --------------------------------------------------------------------------- #
def _symptom_fields(symptom) -> Dict:
    """Normalise the 'what is happening rn' input into {canonical, hints}. A dict
    is the structured form the LLM writes when it calls find_bug (expected/actual/
    area/hints) -- used DIRECTLY, no model translate call. A plain string is a raw
    task; the caller decides whether to translate it."""
    if isinstance(symptom, dict):
        canonical = " ; ".join(
            str(symptom.get(k, "")).strip()
            for k in ("actual", "expected", "area") if str(symptom.get(k, "")).strip())
        hints = [str(h).strip() for h in (symptom.get("hints") or []) if str(h).strip()]
        # pull identifier-looking words out of the free-text fields too
        for k in ("area", "actual", "expected"):
            for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", str(symptom.get(k, ""))):
                if w.lower() not in _STOP:
                    hints.append(w)
        return {"canonical": canonical[:300], "hints": list(dict.fromkeys(hints))[:12]}
    return {"canonical": str(symptom or "")[:300], "hints": []}


async def localize_symptom(root: str, task: str, model: str, budget=None,
                           fast_model: str = "", top_k: int = 6,
                           prefilter_cap: int = 40, symptom=None,
                           seed_files: Optional[List[str]] = None) -> List:
    """Locate the code a described symptom is about, best-first, each Finding
    carrying packaged context for the fixer. Empty list only when nothing in the
    repo matches the symptom at all (caller may then fall back to a broad pass).

    `symptom` (a structured dict written by the LLM's find_bug call) is used
    directly with NO translate model call. `seed_files` are files a cheap
    deterministic search (ripgrep/find_symbol) already flagged -- unioned into the
    canonicalise set so the rank runs where the symptom actually points."""
    from thinking.auditor import Finding, Signal
    from thinking import canonical_diff as cd

    if isinstance(symptom, dict):
        tr = _symptom_fields(symptom)
        if not tr["hints"] and not tr["canonical"]:
            tr = await translate_symptom(task, (fast_model or model), budget=budget)
    else:
        # B1 — a plain-STRING symptom (or None) is TRANSLATED, not used verbatim.
        # _symptom_fields would return hints=[] for a string, which kills the 5.0
        # name-hit term in _rank_lexical (its strongest localizer); translate_symptom
        # regenerates the hints (and degrades to keyword extraction if the model
        # call fails, so this never hard-fails).
        tr = await translate_symptom(task, (fast_model or "").strip()
                                     or (model or "").strip(), budget=budget)
    query = (tr["canonical"] + " " + " ".join(tr["hints"])).strip()
    hint_toks = set()
    for h in tr["hints"]:
        hint_toks |= cd._ident_tokens(h)
    hint_toks |= _keywords(tr["canonical"])
    # Stage 1 synonym expansion — widen the FILE prefilter with concept synonyms
    # (programming thesaurus + guarded WordNet), so a file that shares only a synonym
    # ("terminate" for "kill", "conf" for "config") still becomes a candidate. No
    # repo-vocab filter here: a garbage synonym matches no file, so prefilter_files'
    # own substring search is the codebase sense-filter at this stage.
    try:
        from thinking import synonyms as _syn
        syn = _syn.expand(list(tr["hints"]) + sorted(_keywords(tr["canonical"])))
        if syn:
            hint_toks |= syn
            logger.debug(f"localize: synonym expansion added {len(syn)} term(s).")
    except Exception as ex:
        logger.debug(f"localize: synonym expansion skipped ({ex}).")

    # 2. TARGET the suspicious files (cheap, no parse), unioned with any files a
    #    deterministic search already flagged; bounded whole-repo index only when
    #    nothing matched at all.
    only = cd.prefilter_files(root, hint_toks, cap=prefilter_cap)
    if seed_files:
        only = list(dict.fromkeys(list(seed_files) + only))
    if only:
        _ui("log_thought", f"Localize: {len(only)} file(s) match the symptom "
            f"hints; canonicalising those.")
    units = cd.function_units(root, only_files=only or None,
                              max_files=4000 if only else 1200)
    if not units:
        logger.info("localize: no functions indexed for the symptom.")
        return []

    lexical = _rank_lexical(units, query, tr["hints"])
    # Stage 2 — SEMANTIC route. PREFER the precomputed summary cache: it embeds only
    # the ONE prompt and cosine-ranks cached function-summary vectors (no per-run corpus
    # embedding -> no timeout). Fall back to the bounded, time-boxed per-run embed when
    # the cache is cold/unavailable, and kick a background build so the next run is fast.
    vector = None
    routed = None
    try:
        from thinking import summary_cache as _sc
        routed = _sc.route(root, query, only_files=only or None)
    except Exception as ex:
        logger.debug(f"localize: summary-cache route unavailable ({ex}).")
    if routed:
        pos = {(u["file"], u["line"]): i for i, u in enumerate(units)}
        vector = [pos[k] for r in routed for k in ((r["file"], r["line"]),) if k in pos]
        logger.info(f"localize: routed {len(vector)}/{len(routed)} function(s) via the "
                    f"summary cache (query-only, no per-run embed).")
    else:
        try:
            from thinking import summary_cache as _sc
            _sc.prebuild_async(root)          # build for next time; this run uses embed
        except Exception:
            pass
        # The per-run embed is a BLOCKING CPU call, so it is bounded (_VECTOR_MAX) and
        # time-boxed via asyncio.wait (NOT wait_for, which would await the un-cancellable
        # thread): the wait returns AT the timeout, leaves the thread running in the
        # background, and stays cancellable so Stop unwinds the engine.
        vmax, vtimeout = _vec_budget()
        if len(units) <= vmax:
            embed_idx = list(range(len(units)))                # embed the whole domain
        else:
            embed_idx = [i for i, _ in lexical[:vmax]]         # bound a huge corpus
            logger.info(f"localize: corpus {len(units)} over embed cap {vmax}; vector "
                        f"ranks the lexical top-{len(embed_idx)} (raise "
                        f"AEVE_COLD_VECTOR_MAX, or let the cache build, for full recall).")
        if embed_idx:
            embed_units = [units[i] for i in embed_idx]
            fut = asyncio.ensure_future(asyncio.to_thread(_rank_vector, embed_units, query))
            done, _pending = await asyncio.wait({fut}, timeout=vtimeout)
            v = None
            if fut in done:
                try:
                    v = fut.result()
                except Exception as ex:
                    logger.debug(f"localize: vector rank failed ({ex}); lexical only.")
            else:
                fut.add_done_callback(lambda f: f.cancelled() or f.exception())
                logger.info(f"localize: vector rank exceeded {vtimeout:.0f}s over "
                            f"{len(embed_units)} function(s); using lexical only "
                            f"(the embedder is the bottleneck — the cache is building).")
            if v is not None:
                vector = [embed_idx[j] for j in v if j < len(embed_idx)]
    if not lexical and not vector:
        logger.info("localize: symptom did not rank any function; nothing to "
                    "hand the fixer.")
        return []
    order = _fuse_ranks(lexical, vector)

    try:
        from aeve_flow.repo_graph import build_repo
        srcs = _load_sources(root, sorted({u["file"] for u in units}))
        rg = build_repo(srcs)
    except Exception as ex:
        logger.debug(f"localize: repo graph unavailable ({ex}).")
        rg, srcs = None, {}

    lex_score = {i: s for i, s in lexical}
    findings = []
    for i in order[:top_k]:
        u = units[i]
        why = (f"symptom localises to `{u['name']}` "
               f"({tr['canonical'][:100]})")
        f = Finding(
            file=u["file"], line=u["line"], title=why,
            signals=[Signal("localize", u["file"], u["line"], why, "cold-locate")],
            score=4.0)  # MEDIUM: a candidate; the fixer's single pass is the judge
        f.enrichment = _package_context(rg, srcs, u)
        f._cold = {"name": u["name"], "start": u["line"], "end": u["end_line"],
                   "raw": u["raw"], "canonical": tr["canonical"],
                   "rank": float(lex_score.get(i, 0.0))}
        findings.append(f)
    logger.info(f"localize: {len(findings)} candidate site(s) from "
                f"{len(units)} function(s) across {len(only) or 'all'} file(s).")
    return findings


def _ws_rel(abspath: str, root: str) -> str:
    """Path for aeve_edit/aeve_read, which resolve against the WORKSPACE root (not
    the audit `root`). When an audit is scoped to a sub-project they differ, so a
    rel-to-root path resolves wrong ('file not found'). Return it relative to the
    workspace; fall back to rel-to-root if it sits outside the workspace."""
    try:
        from thinking.executor import workspace_root
        r = os.path.relpath(os.path.abspath(abspath), workspace_root())
        if not r.startswith(".."):
            return r.replace("\\", "/")
    except Exception:
        pass
    try:
        return os.path.relpath(os.path.abspath(abspath), os.path.abspath(root)).replace("\\", "/")
    except Exception:
        return abspath


def _load_sources(root: str, rels: List[str], max_bytes: int = 400_000) -> Dict[str, str]:
    root = os.path.abspath(root)
    out: Dict[str, str] = {}
    for rel in rels:
        p = os.path.join(root, rel)
        try:
            if os.path.getsize(p) <= max_bytes:
                out[rel] = open(p, "r", encoding="utf-8", errors="replace").read()
        except Exception:
            continue
    return out


# --------------------------------------------------------------------------- #
# 5. FIX — one guarded model pass per site, through the aeve_edit syntax gate
# --------------------------------------------------------------------------- #
_FIX_SYS = (
    "You are a precise bug fixer. You are given a BUG REPORT and ONE suspicious "
    "code region with its dependent context. Decide, from the actual code, whether "
    "THIS region contains the described defect.\n"
    "A defect can be WRONG code (a flipped operator, a bad constant) OR MISSING "
    "code — a required call that was removed or commented out (a missing free()/"
    "PyMem_Free (leak), a missing OpenProcess/close/return, a dropped bounds check). "
    "The reported symptom tells you WHAT should happen; if the statement that makes "
    "it happen is absent, the fix is to INSERT it.\n"
    "- If there is a defect, reply with ONLY minimal aider-style edits, each exactly:\n"
    "<<<<<<< SEARCH\n<lines copied verbatim from the region>\n=======\n"
    "<the corrected lines>\n>>>>>>> REPLACE\n"
    "Copy SEARCH lines EXACTLY from the region. To INSERT a missing statement, put "
    "an existing adjacent line in SEARCH and repeat it in REPLACE with the new "
    "statement added in the correct place (right indentation, before the return / "
    "after the allocation). Change as little as possible.\n"
    "- If this region is correct and does NOT contain the described defect, reply "
    "with exactly the single word NONE.\n"
    "Do NOT invent a bug to have something to fix. Do NOT rewrite correct code. "
    "No prose, no fences, no explanation — edits or NONE.")


async def fix_localized(root: str, findings: List, task: str, model: str,
                        budget=None, timeout: float = 90.0,
                        concurrency: int = 3) -> Tuple[int, List]:
    """ONE guarded LLM pass per localized site. Returns (files_changed, acted).
    `acted` is the subset of findings the model actually edited (for reporting).
    Edits apply through aeve_edit, so the syntax gate reverts any that break the
    file. A site the model answers NONE on is left untouched — that opt-out is
    what keeps a weak model from 'fixing' correct code into a bug."""
    if not model or not findings:
        return 0, []
    from thinking.llm import acompletion
    from thinking.fixer import _parse_edits, _batches_for, _snap_search
    from thinking.executor import execute_tool

    # DEDUP: never run two fix passes over the same region — duplicate candidates
    # (a function reachable via several hints) would otherwise insert a missing
    # call twice / apply the same edit twice.
    seen, uniq = set(), []
    for f in findings:
        cold = getattr(f, "_cold", None)
        key = (f.file, cold.get("start"), cold.get("end")) if cold else (f.file, f.line)
        if key in seen:
            continue
        seen.add(key)
        uniq.append(f)
    findings = uniq

    sem = asyncio.Semaphore(max(1, concurrency))
    changed = 0
    acted: List = []
    lock = asyncio.Lock()

    async def _one(f) -> None:
        nonlocal changed
        cold = getattr(f, "_cold", None)
        if not cold:
            return
        usr = (f"BUG REPORT:\n{(task or '')[:2000]}\n\n"
               f"SUSPECTED DEFECT: {cold.get('canonical', '')}\n\n"
               f"{f.enrichment[:_ENRICH_MAX]}")
        async with sem:
            try:
                r = await asyncio.wait_for(acompletion(
                    model, [{"role": "system", "content": _FIX_SYS},
                            {"role": "user", "content": usr}],
                    temperature=0.0, max_tokens=1100, budget=budget,
                    phase="fix"), timeout=timeout)
                txt = (r.choices[0].message.content or "").strip()
            except Exception as ex:
                logger.debug(f"localize fix call failed on {f.loc()}: {ex}")
                return
        if not txt or txt.strip().upper().startswith("NONE"):
            logger.info(f"localize fix: model returned NONE for {f.loc()} "
                        f"(left untouched).")
            return
        edits = _parse_edits(txt)
        if not edits:
            return
        # E2 — strip the `N| ` prefixes the numbered region invited the model to copy,
        # then SNAP each SEARCH against the CURRENT file so aeve_edit's exact-match
        # can't silently drop a fix on prefix/whitespace drift; reading the file now
        # also reflects any edit an earlier tier already applied.
        apath = os.path.join(os.path.abspath(root), f.file)
        try:
            cur_src = open(apath, "r", encoding="utf-8", errors="replace").read()
        except Exception:
            cur_src = cold.get("raw", "") or ""
        snapped = []
        for se, rp in edits:
            se2, rp2 = _strip_ln_prefixes(se), _strip_ln_prefixes(rp)
            hit = _snap_search(se2, cur_src) if cur_src else se2
            if hit and hit.strip():
                snapped.append((hit, rp2))
            else:
                logger.debug(f"localize fix: SEARCH did not match {f.file}; "
                             f"skipped one edit.")
        if not snapped:
            return
        edit_rel = _ws_rel(apath, root)
        payload = {"edits": [
            {"file": edit_rel,
             "batches": _batches_for(cold["start"], cold["end"]),
             "search_block": se, "replace_block": rp} for se, rp in snapped]}
        try:
            res = str(await execute_tool("aeve_edit", payload))
        except Exception as ex:
            logger.debug(f"localize fix: aeve_edit raised on {f.file}: {ex}")
            return
        if not res.startswith("Error") and "applied" in res.lower():
            async with lock:
                changed += 1
                acted.append(f)
            logger.info(f"localize fix: applied {len(snapped)} edit(s) in {f.file} "
                        f"(`{cold['name']}`).")
        else:
            logger.debug(f"localize fix: aeve_edit did not apply in {f.file}: "
                         f"{res[:160]}")

    await asyncio.gather(*[_one(f) for f in findings])
    logger.info(f"localize fix: {changed} file(s) changed across "
                f"{len(findings)} candidate site(s).")
    return changed, acted


# --------------------------------------------------------------------------- #
# CHEAP deterministic locate (ripgrep + find_symbol) — NO per-file LLM agents
# --------------------------------------------------------------------------- #
_SRC_EXT_RE = re.compile(
    r"([\w./\\-]+\.(?:py|c|h|cc|cpp|cxx|hpp|hh|js|jsx|ts|tsx|go|rs|java|rb|php|"
    r"cs|swift|kt|scala|lua|dart|m|mm))", re.I)


_SYM_TIMEOUT = 12.0     # find_symbol builds a symbol graph + embedder index; never
                        # let that block the run -- it is a fallback, not the path.


async def _deterministic_locate(root: str, hints: List[str], budget=None,
                                cap: int = 12) -> List[str]:
    """Find candidate files WITHOUT a per-file model call. `ripgrep` is the PRIMARY
    search — fast, no index. `find_symbol` is a FALLBACK, run only when ripgrep comes
    up thin, and TIME-BOUNDED: it triggers a symbol-graph + semantic-index (embedder)
    build that can be slow or hang on a big repo, so it must never gate the run."""
    from thinking.executor import execute_tool
    aroot = os.path.abspath(root)
    scored: Dict[str, int] = {}
    idents = [h for h in hints if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{2,}", h)][:6]

    def _collect(outs):
        for txt in outs:
            if not txt or "No matches" in txt or "unavailable" in txt:
                continue
            for m in _SRC_EXT_RE.finditer(txt):
                raw = m.group(1).replace("\\", "/")
                cand, ap = raw, os.path.join(aroot, raw)
                if not os.path.isfile(ap) and os.path.isabs(raw) and os.path.isfile(raw):
                    try:
                        cand = os.path.relpath(raw, aroot).replace("\\", "/")
                    except Exception:
                        cand = raw
                if cand.startswith("../"):
                    continue
                scored[cand] = scored.get(cand, 0) + 1

    async def _grep(h: str):
        try:
            return str(await execute_tool("ripgrep", {"regex_query": h}))
        except Exception:
            return ""

    # 1. ripgrep FIRST (fast, no index build)
    _collect(await asyncio.gather(*[_grep(h) for h in idents]))

    # 2. find_symbol ONLY when ripgrep was thin, and time-bounded so it can't hang.
    if len(scored) < 3 and idents and _use_find_symbol():
        async def _sym(h: str):
            try:
                return str(await execute_tool("find_symbol", {"query": h}))
            except Exception:
                return ""
        try:
            _collect(await asyncio.wait_for(
                asyncio.gather(*[_sym(h) for h in idents]), timeout=_SYM_TIMEOUT))
        except asyncio.TimeoutError:
            logger.info("find_bug: find_symbol timed out; using ripgrep results only.")
        except Exception as ex:
            logger.debug(f"find_bug: find_symbol fallback skipped ({ex}).")

    ranked = sorted(scored, key=lambda p: -scored[p])[:cap]
    logger.info(f"find_bug: cheap search flagged {len(ranked)} file(s) from "
                f"{len(idents)} hint(s) (ripgrep primary).")
    return ranked


def _use_find_symbol() -> bool:
    """find_symbol is an opt-OUT fallback. Disable with AEVE_LOCATE_FIND_SYMBOL=0 or
    config.locate_find_symbol=False (e.g. when the symbol index / embedder is slow)."""
    import os as _os
    v = _os.environ.get("AEVE_LOCATE_FIND_SYMBOL")
    if v is not None:
        return v not in ("0", "false", "no")
    try:
        from config import DEFAULT_CONFIG as _cfg
        return bool(getattr(_cfg, "locate_find_symbol", True))
    except Exception:
        return True


# --------------------------------------------------------------------------- #
# FINGERPRINT PASS — deterministic anti-patterns -> LLM confirm-JSON (batched) ->
#                    adaptive per-file fix agents (through the syntax gate).
# --------------------------------------------------------------------------- #
# EXACT anti-patterns are unambiguous (a 2-arg abspath IS a join; `!= NULL` right
# after an alloc IS the flipped guard) -> auto-confirmed, no LLM confirm needed.
# CANDIDATE classes (`<`/`>` direction, which except should be OSError) can't be
# decided structurally -> the LLM judges them in the confirm-JSON.
# EXACT = structurally unambiguous -> auto-confirmed (no model). arg_count_mismatch
# and import_break resolve deterministically over the whole repo with ~0 false
# positives. struct_field_unknown is deliberately NOT here: real system-level C
# aliases fields through #defines, anonymous unions, and headers we can't see, so a
# missing field is a *candidate* the model must judge with both sides in front of it.
_EXACT_CLASSES = {"loop_breaks_first", "abspath_for_join", "null_check_inverted",
                  "null_deref_flip", "syntax_broken", "arg_count_mismatch",
                  "import_break"}
_CANDIDATE_CLASSES = {"except_mismatch", "inverted_compare", "struct_field_unknown"}

_FIXHINT = {
    "loop_breaks_first": "remove the unconditional `if True: break` (or restore the "
                         "real condition) so the loop iterates.",
    "abspath_for_join": "replace os.path.abspath(...) with os.path.join(...) "
                        "(and `pjoin = os.path.abspath` with `pjoin = os.path.join`).",
    "null_check_inverted": "flip the guard from `!= NULL` to `== NULL` so it errors "
                           "on allocation FAILURE, not success.",
    "null_deref_flip": "flip the guard from `== NULL` to `!= NULL`.",
    "except_mismatch": "change `except ValueError` to `except OSError`.",
    "inverted_compare": "flip the comparison operator ONLY if it is genuinely "
                        "inverted for this metric (e.g. `<=` -> `>=`).",
    "syntax_broken": "fix the syntax error (usually a mis-indented injected line).",
    "arg_count_mismatch": "make the call match the function's real signature — pass "
                          "the correct number of arguments (the definition and its "
                          "arity are given in the context).",
    "import_break": "fix the import: either import the name that the target module "
                    "actually defines, or import from the module that defines it "
                    "(the target module and missing name are given in the context).",
    "struct_field_unknown": "use a field the struct actually declares (the struct's "
                            "real field set is given in the context) — likely a typo "
                            "or a renamed field the accessor was not updated for.",
}


def _antipattern_findings(root: str, only_files: Optional[List[str]],
                          klasses: Optional[set] = None, radius: int = 5) -> List:
    """Run the fingerprint detector and wrap each hit as an auditor.Finding with a
    numbered region (for the fixer) and its class stashed on `_cold`."""
    from thinking.auditor import Finding, Signal
    try:
        from thinking import fingerprint as _fp
    except Exception as ex:
        logger.debug(f"fingerprint unavailable: {ex}")
        return []
    hits = _fp.find_antipatterns(root, files=only_files, klasses=klasses)
    out: List = []
    src_cache: Dict[str, List[str]] = {}
    aroot = os.path.abspath(root)
    for h in hits:
        rel = h["file"]
        if rel not in src_cache:
            try:
                src_cache[rel] = open(os.path.join(aroot, rel), "r",
                                      encoding="utf-8", errors="replace").read().splitlines()
            except Exception:
                src_cache[rel] = []
        lines = src_cache[rel]
        ln = int(h.get("line") or 0)
        lo = max(1, ln - radius)
        hi = min(len(lines), ln + radius)
        region = "\n".join(f"{i:>5}| {lines[i-1]}" for i in range(lo, hi + 1)) if lines else ""
        f = Finding(file=rel, line=ln, title=h["message"],
                    signals=[Signal("antipattern", rel, ln, h["message"], h["klass"])],
                    score=6.0 if h.get("severity") == "high" else 4.0,
                    enrichment="CODE:\n" + region)
        f._cold = {"klass": h["klass"], "start": lo, "end": hi,
                   "evidence": h.get("evidence", ""), "line": ln}
        out.append(f)
    return out


def _crossfile_findings(root: str, only_files: Optional[List[str]],
                        radius: int = 4) -> List:
    """INTERCONNECTED-FILE bugs (cross-file signature/arg-count mismatch). Each
    finding packages BOTH sides — the call-site region AND the definition's location
    and real signature — so the fixer can make a coordinated cross-file fix instead
    of guessing the arity."""
    from thinking.auditor import Finding, Signal
    try:
        from thinking import crossfile as _cf
    except Exception as ex:
        logger.debug(f"crossfile unavailable: {ex}")
        return []
    hits = _cf.find_crossfile_bugs(root, only_files=only_files)
    out: List = []
    aroot = os.path.abspath(root)

    def _region(rel: str, ln: int) -> str:
        try:
            lines = open(os.path.join(aroot, rel), "r", encoding="utf-8",
                         errors="replace").read().splitlines()
        except Exception:
            return ""
        lo, hi = max(1, ln - radius), min(len(lines), ln + radius)
        return "\n".join(f"{i:>5}| {lines[i-1]}" for i in range(lo, hi + 1))

    for h in hits:
        rel = h["file"]
        ln = int(h.get("line") or 0)
        call_region = _region(rel, ln)
        def_region = _region(h.get("def_file", ""), int(h.get("def_line") or 0))
        klass = h["klass"]
        if klass == "arg_count_mismatch":
            site_hdr, tail = "CALL SITE", (
                "Fix the CALL to match the definition's signature (or the "
                "definition + all its callers, if the new arity is intended).")
        elif klass == "import_break":
            site_hdr, tail = "IMPORT SITE", _FIXHINT["import_break"]
        elif klass == "struct_field_unknown":
            site_hdr, tail = "ACCESS SITE", _FIXHINT["struct_field_unknown"]
        else:
            site_hdr, tail = "CALL SITE", _FIXHINT.get(klass, "")
        enrich = (f"{site_hdr}:\n" + call_region +
                  f"\n\nDEFINITION ({h.get('def_file')}:{h.get('def_line')}):\n"
                  + def_region + "\n\n" + tail)
        lo = max(1, ln - radius)
        f = Finding(file=rel, line=ln, title=h["message"],
                    signals=[Signal("crossfile", rel, ln, h["message"], h["klass"])],
                    score=6.0, enrichment=enrich)
        f._cold = {"klass": h["klass"], "start": lo, "end": ln + radius,
                   "evidence": h.get("evidence", ""), "line": ln,
                   "def_file": h.get("def_file"), "def_line": h.get("def_line")}
        out.append(f)
    return out


async def confirm_bugs_json(findings: List, task: str, model: str, budget=None,
                            chunk: int = 20) -> List:
    """Batch the detected bugs to the LLM to FILL A CONFIRM-JSON. Exact-class hits
    are auto-confirmed (structurally unambiguous); only the CANDIDATE classes are
    sent to the model, which returns `{"bugs":[{"id":<i>,"real":true|false}]}`. The
    surviving set is what the fix fan-out sizes itself to."""
    exact = [f for f in findings if f._cold["klass"] in _EXACT_CLASSES]
    cand = [f for f in findings if f._cold["klass"] in _CANDIDATE_CLASSES]
    confirmed = list(exact)
    if not cand or not model:
        return confirmed + ([] if cand and not model else [])
    from thinking.llm import acompletion
    sysmsg = (
        "You are validating candidate bugs a static detector flagged. Each finding "
        "states its own suspected defect and shows the CODE (and, for cross-file "
        "findings, BOTH the access/call site AND the definition). Candidate types you "
        "may see: an inverted comparison for a threshold; an `except` catching the "
        "wrong error; or a struct-field access whose field is not declared in the "
        "struct shown. For struct-field cases be CAREFUL: real C aliases fields via "
        "`#define`, anonymous unions, or platform headers not shown — mark real=true "
        "ONLY if the access is plainly a typo/rename against the struct given, not a "
        "field that could legitimately come from elsewhere. "
        "Reply ONLY with JSON: {\"bugs\":[{\"id\":<int>,\"real\":true|false}]}. "
        "Default real=false unless the code plainly matches the reported symptom.")
    for i in range(0, len(cand), chunk):
        part = cand[i:i + chunk]
        listing = "\n".join(
            f'id {j}: {f.loc()} [{f._cold["klass"]}] {f.title}\n{f.enrichment[:500]}'
            for j, f in enumerate(part))
        try:
            r = await acompletion(model, [{"role": "system", "content": sysmsg},
                                          {"role": "user", "content":
                                           f"REPORT:\n{(task or '')[:800]}\n\n{listing}"}],
                                  temperature=0.0, max_tokens=500, budget=budget,
                                  phase="research")
            txt = (r.choices[0].message.content or "").strip()
            s, e = txt.find("{"), txt.rfind("}")
            obj = json.loads(txt[s:e + 1]) if s >= 0 else {"bugs": []}
            real_ids = {int(b["id"]) for b in obj.get("bugs", [])
                        if b.get("real") and isinstance(b.get("id"), int)}
            confirmed += [part[j] for j in real_ids if 0 <= j < len(part)]
        except Exception as ex:
            logger.debug(f"confirm-json chunk failed ({ex}); keeping candidates as-is.")
            confirmed += part
    logger.info(f"confirm-json: {len(exact)} exact + {len(confirmed) - len(exact)} "
                f"model-confirmed candidate(s) = {len(confirmed)} bug(s).")
    return confirmed


_FIX_BATCH_SYS = (
    "You are fixing CONFIRMED bugs in ONE file. For EACH listed bug, output a "
    "minimal aider-style edit, exactly:\n"
    "<<<<<<< SEARCH\n<lines copied verbatim from the region>\n=======\n"
    "<the corrected lines>\n>>>>>>> REPLACE\n"
    "Copy SEARCH lines EXACTLY from the numbered regions above (do NOT include the "
    "`  N| ` line-number prefix). Change ONLY what the bug requires. No prose, no "
    "fences — edits only.")


async def fix_bugs_multiagent(root: str, bugs: List, model: str, budget=None,
                              cap: int = 8, timeout: float = 90.0):
    """ADAPTIVE fan-out: group the confirmed bugs by file and launch ONE fix agent
    per file (count scaled to the number of affected files, capped). Each agent gets
    its file + all its bugs and emits SEARCH/REPLACE edits, applied through
    aeve_edit's syntax gate. Returns (files_changed, fixed_bugs)."""
    from collections import defaultdict
    if not model or not bugs:
        return 0, []
    from thinking.llm import acompletion
    from thinking.fixer import _parse_edits, _batches_for, _snap_search
    from thinking.executor import execute_tool

    by_file: Dict[str, List] = defaultdict(list)
    for b in bugs:
        by_file[b.file].append(b)
    n_agents = max(1, min(len(by_file), cap))
    _ui("log_thought", f"Fix: {len(bugs)} confirmed bug(s) across {len(by_file)} "
        f"file(s) → launching {len(by_file)} fix agent(s) ({n_agents} in parallel).")
    sem = asyncio.Semaphore(n_agents)
    changed = 0
    fixed: List = []
    lock = asyncio.Lock()

    async def _one(rel: str, fbugs: List):
        nonlocal changed
        ap = os.path.join(os.path.abspath(root), rel)
        try:
            src = open(ap, "r", encoding="utf-8", errors="replace").read()
        except Exception:
            return
        # aeve_edit resolves `file` against the WORKSPACE root, NOT the audit root.
        # When the audit is scoped to a sub-project they differ, so a rel relative
        # to `root` resolves to the wrong path ("file not found"). Make it
        # workspace-relative (mirrors thinking.fixer).
        edit_rel = _ws_rel(ap, root)
        lines = src.splitlines()
        # SNIPER WINDOWS: send only the enclosing function (or a ±radius fallback) of
        # each confirmed bug — NOT the whole file. Far fewer tokens, and no >1500-line
        # blind spot (a bug below line 1500 used to be unmatchable). Still BATCHED: one
        # agent fixes all of THIS file's windowed bugs in a single call, and the
        # per-file fan-out above still runs the files in parallel.
        try:
            from thinking import canonical_diff as cd
            units = cd.function_units(root, only_files=[rel])
        except Exception:
            units = []
        blocks, used = _bug_windows(rel, lines, units, fbugs)
        if not blocks:
            return
        if len(used) < len(fbugs):
            logger.info(f"fix agent: {rel} — windowed {len(used)}/{len(fbugs)} bug(s) "
                        f"within budget; the rest defer to a later pass.")
        fbugs = used
        buglist = "\n".join(
            f"- line {b._cold['line']} [{b._cold['klass']}]: "
            f"{_FIXHINT.get(b._cold['klass'], b.title)}" for b in fbugs)
        usr = (f"FILE `{rel}` (relevant regions only, numbered by real line):\n"
               + "\n\n".join(blocks)
               + f"\n\nCONFIRMED BUGS TO FIX:\n{buglist}")
        async with sem:
            try:
                r = await asyncio.wait_for(acompletion(
                    model, [{"role": "system", "content": _FIX_BATCH_SYS},
                            {"role": "user", "content": usr}],
                    temperature=0.0, max_tokens=1400, budget=budget,
                    phase="fix"), timeout=timeout)
                txt = (r.choices[0].message.content or "").strip()
            except Exception as ex:
                logger.debug(f"fix agent failed on {rel}: {ex}")
                return
        edits = _parse_edits(txt)
        if not edits:
            return
        # E2 — strip `N| ` prefixes and snap each SEARCH against the real file so a
        # prefix-contaminated or whitespace-drifted block isn't silently dropped.
        snapped = []
        for se, rp in edits:
            hit = _snap_search(_strip_ln_prefixes(se), src)
            if hit and hit.strip():
                snapped.append((hit, _strip_ln_prefixes(rp)))
        if not snapped:
            return
        payload = {"edits": [
            {"file": edit_rel, "batches": _batches_for(1, len(lines) + 1),
             "search_block": se, "replace_block": rp} for se, rp in snapped]}
        try:
            res = str(await execute_tool("aeve_edit", payload))
        except Exception as ex:
            logger.debug(f"fix agent aeve_edit raised on {rel}: {ex}")
            return
        if not res.startswith("Error") and "applied" in res.lower():
            async with lock:
                changed += 1
                fixed.extend(fbugs)
            logger.info(f"fix agent: {rel} — applied {len(snapped)} edit(s) for "
                        f"{len(fbugs)} bug(s).")
        else:
            logger.debug(f"fix agent: aeve_edit did not apply in {rel}: {res[:140]}")

    await asyncio.gather(*[_one(rel, fb) for rel, fb in by_file.items()])
    logger.info(f"fix agents: {changed}/{len(by_file)} file(s) changed.")
    return changed, fixed


# --------------------------------------------------------------------------- #
# THE LADDER — cheap locate -> guarded fix -> scoped adaptive subagents ->
#              ask the user. Driven by the LLM-supplied structured symptom.
# --------------------------------------------------------------------------- #
_STRONG_RANK = 5.0        # a hint matched a function NAME -> confident localization


def _locate_report(findings: List, how: str) -> str:
    try:
        from thinking.auditor import render_report
        body = render_report(findings, total=len(findings))
    except Exception:
        body = "\n".join(f"- {getattr(f, 'title', '')} ({f.loc()})" for f in findings)
    return f"_Cold lane via {how}._\n\n" + body


async def cold_locate_and_fix(root: str, symptom, model: str, budget=None,
                              fast_model: str = "", want_fix: bool = True,
                              fixer_model: str = "", ask_user=None,
                              top_k: int = 6, scoped_max: int = 6,
                              seed_files: Optional[List[str]] = None,
                              _allow_recurse: bool = True) -> Dict:
    """The cold lane as an escalation LADDER, not a hardcoded fan-out:

      0. INVARIANTS: deterministic contract rules over the suspicious files catch
         the ABSENCE (missing free) + off-by-one class vector/diff can't see.
      1. cheap deterministic locate (ripgrep + find_symbol + canonical rank)
      2. confident hit  -> ONE guarded fix pass (no subagents)
      3. not confident but a SMALL suspicious set -> scoped adaptive subagents
         (exactly those files, count scaled to them — never a blind 8)
      4. can't find it cheaply + thin detail -> ASK THE USER what's happening

    `symptom` is the structured 'what is happening rn' the LLM writes when it calls
    find_bug ({expected, actual, area, hints}); a plain string also works.
    `seed_files` are files a caller already flagged (e.g. git-HEAD divergence) --
    used as leads, not reverted. Returns {status, changed, findings, report, ...}."""
    from thinking.auditor import fix_findings
    tr = _symptom_fields(symptom)
    raw = tr["canonical"] or (symptom if isinstance(symptom, str) else "")
    hints = tr["hints"] or sorted(_keywords(raw))
    _fx = (fixer_model or model or "").strip()

    # 1. PRIMARY LOCATOR — the SEMANTIC domain match: translate the symptom
    #    ("syntax -> english") then APPROXIMATE-match it against the code (vector /
    #    canonical rank over the function corpus). This is the main path. Ripgrep is
    #    NOT run here — hardcoding a keyword grep to run first is what made the loop
    #    rigid and handed the fixer whatever merely keyword-matched.
    seed = list(seed_files or [])
    cands = await localize_symptom(root, raw, model, budget=budget,
                                   fast_model=fast_model, top_k=top_k,
                                   symptom=symptom, seed_files=seed or None)

    # 2. FALLBACK ONLY — if the semantic locator matched NOTHING (no embedder, or the
    #    symptom shares no vocabulary with the code at all), then and only then fall
    #    back to the cheap ripgrep keyword search and re-localize over what it flags.
    #    Ripgrep is the safety net, never the default gate.
    if not cands:
        rg_seed = await _deterministic_locate(root, hints, budget=budget)
        if rg_seed:
            seed = list(dict.fromkeys(seed + rg_seed))
            cands = await localize_symptom(root, raw, model, budget=budget,
                                           fast_model=fast_model, top_k=top_k,
                                           symptom=symptom, seed_files=seed)
    strong = [c for c in cands
              if getattr(c, "_cold", {}).get("rank", 0.0) >= _STRONG_RANK]
    target = strong or cands

    # 0/2b. INVARIANT tier over the suspicious C files -- the leak/off-by-one class
    # that is INVISIBLE to localization (you can't search for a `free` that was
    # commented out). Deterministic; fixed by the region fixer in the same pass.
    inv_files = list(dict.fromkeys(
        list(seed or []) + [c.file for c in cands]))
    # D1 — invariants (missing free / off-by-one) are cheap deterministic tree-sitter
    # passes that catch OMISSION bugs localization is blind to, so scan the WHOLE repo
    # by default and narrow ONLY when a caller handed concrete leads — the exact rule
    # the fingerprint tier uses below. Scoping them to localize's small top-k re-hides
    # the very class this tier exists to catch.
    inv_scope = inv_files if seed_files else None
    inv: List = []
    try:
        from thinking import invariants as _inv
        inv = _inv.find_invariant_bugs(root, only_files=inv_scope)
    except Exception as ex:
        logger.debug(f"invariant tier skipped: {ex}")
    inv_changed = 0
    if inv and want_fix:
        inv_changed = await fix_findings(root, inv, _fx, budget=budget)

    # 0a. FINGERPRINT anti-patterns -> LLM confirm-JSON (batched) -> ADAPTIVE
    #     per-file fix agents. The EXACT layer: structurally-unambiguous bugs
    #     (flipped null guard, join->abspath, unconditional break) plus the
    #     model-judged candidates (inverted comparison, wrong except).
    #
    #  SCOPE: scan the WHOLE scoped repo, and narrow to specific files ONLY when a
    #  caller handed us concrete leads (seed_files = git-divergence or det-HIGH
    #  sites). localize always returns a small top-k set, so its SIZE is NOT
    #  evidence the bug is confined to those files — treating it as such is exactly
    #  why a framework-wide "audit everything" scanned 6 of 84 files and missed the
    #  rest ("2 anti-pattern hits", "0 located"). Fingerprint/crossfile are cheap
    #  deterministic tree-sitter passes; whole-repo is the right default.
    fp_files = inv_files if seed_files else None
    fp = _antipattern_findings(root, only_files=fp_files)
    # INTERCONNECTED-FILE bugs: cross-file signature/arg-count mismatches. The def
    # index is built repo-wide regardless of fp_files, so a call in a suspicious
    # file is still checked against a definition anywhere.
    try:
        fp += _crossfile_findings(root, only_files=fp_files)
    except Exception as ex:
        logger.debug(f"crossfile stage skipped: {ex}")
    fp_changed, fp_fixed = 0, []
    if fp:
        _ui("log_thought", f"find_bug: {len(fp)} anti-pattern bug(s) detected → "
            f"confirming (batched JSON) then fixing.")
        confirmed = await confirm_bugs_json(fp, raw, model, budget=budget) if model else fp
        if want_fix and confirmed:
            fp_changed, fp_fixed = await fix_bugs_multiagent(
                root, confirmed, _fx, budget=budget)
        else:
            fp_fixed = confirmed

    # 3. confident cheap localization -> guarded single fix pass, NO subagents.
    #    Fold the fingerprint + invariant results in so one call reports all.
    if target or inv or fp:
        if not want_fix:
            found = (fp_fixed or fp) + inv + target
            return {"status": "located", "changed": 0, "findings": found,
                    "report": _locate_report(found,
                                             "anti-pattern fingerprint + invariants + locate")}
        changed, acted = (await fix_localized(root, target, raw, _fx, budget=budget)
                          if target else (0, []))
        total = changed + inv_changed + fp_changed
        acted_all = acted + inv + fp_fixed
        if total:
            return {"status": "fixed", "changed": total, "findings": acted_all,
                    "report": _locate_report(
                        acted_all, f"fingerprint + invariants + locate → adaptive fix "
                        f"({total} file(s): {fp_changed} anti-pattern agents, "
                        f"{inv_changed} invariant, {changed} located)")}
        if strong or inv or fp:
            found = (fp_fixed or fp) + inv + target
            return {"status": "located", "changed": 0, "findings": found,
                    "report": _locate_report(
                        found, "fingerprint + invariants + locate (no edit applied)")}

    # 4. NOT confident: scoped adaptive subagents, ONLY if the set is small/cheap
    if seed and len(seed) <= scoped_max and model:
        _ui("log_thought", f"find_bug: escalating to scoped subagents over "
            f"{len(seed)} suspicious file(s) (adaptive, not a fixed fan-out).")
        try:
            from thinking.analyzer import nested_analyze
            located = await nested_analyze(root, raw or " ".join(hints), model,
                                           budget=budget, fast_model=fast_model,
                                           only_files=list(seed))
        except Exception as ex:
            logger.warning(f"find_bug: scoped nested failed ({ex}).")
            located = []
        located = [f for f in located if getattr(f, "score", 0.0) >= 4.0][:top_k]
        if located:
            n = await fix_findings(root, located, _fx, budget=budget) if want_fix else 0
            return {"status": "fixed" if n else "located", "changed": n,
                    "findings": located,
                    "report": _locate_report(
                        located, f"scoped subagents over {len(seed)} file(s)"
                        + (f" + fix ({n})" if n else ""))}

    # 5. couldn't find it cheaply AND detail is thin -> ASK THE USER
    q = ("I couldn't pin down the bug with a cheap search, and running a broad scan "
         "would burn a lot of tokens on guesses. What's happening right now — which "
         "function or command, what you expected, and what you actually got?"
         + (f"\n(I searched for: {', '.join(hints[:6])}.)" if hints else ""))
    if ask_user is not None and _allow_recurse:
        try:
            answer = await ask_user(q)
        except Exception:
            answer = ""
        if answer and answer.strip():
            enriched = {"actual": answer.strip(), "hints": hints,
                        "area": (symptom.get("area", "") if isinstance(symptom, dict)
                                 else "")}
            return await cold_locate_and_fix(
                root, enriched, model, budget=budget, fast_model=fast_model,
                want_fix=want_fix, fixer_model=fixer_model, ask_user=None,
                top_k=top_k, scoped_max=scoped_max, _allow_recurse=False)
    return {"status": "need_info", "changed": 0, "findings": [], "question": q,
            "report": "_Couldn't locate the bug cheaply; asking for detail rather "
                      "than firing an expensive scan._\n\n" + q}
