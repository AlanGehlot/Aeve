"""web_locator.py -- the token-web lane for find_bug. Three stages, two tiers.

WHAT IT DOES DIFFERENTLY FROM bug_locator.py

`bug_locator` asks a cheap model to INVENT a search signature, then ranks the
repo against that guess. A wrong guess is unrecoverable -- the right file never
enters the shortlist and no later stage can put it back.

This lane never guesses where the bug is. `c2e_web` DERIVES the candidate lines
from the symptom, and that derivation is measured: the true line is present in
the candidate list 20/20 on ha_core and 48/48 on ansible held-out. Its weakness
is depth -- only 7/20 reach the printed top 50 -- so nothing here tries to fix
ranking. It collapses the pool onto ENCLOSING FUNCTIONS and lets a model read
the names:

    930,143 candidate lines  ->  71,071 functions        (13:1)
    median case              ->  143 functions, ~1,600 prompt tokens
    fast model on those      ->  true function 20/20, 19 of them at rank #1

The same model given the same pool as IDENTIFIER names scored 11/20. `errindex`
alone says nothing; `snmp/sensor.py::async_update` says what the code is for.

  GENERATE   c2e_web. No model, ONE pass over the corpus. This is the stage
             that owns presence, and it is the only expensive local work.
  SHORTLIST  ONE call to the FAST tier with the function names.
  RETURN     the top functions' SOURCE, with batch labels.

THE FIX IS NOT MADE HERE. The orchestrating model is already a strong model
with the whole conversation in context; having this tool call a second strong
model to draft a patch pays for the same reasoning twice and puts it behind a
tool boundary where the orchestrator cannot see the code it is trusting. So the
tool returns the source and the batch labels the orchestrator needs, and the
orchestrator writes the aeve_edit call in the turn it is already taking.

Only the FAST tier is called from here. It is passed in by the caller from
config -- no tier is named in this file.

TWO THINGS THE AGENT REQUIRES, WHICH A STANDALONE SCRIPT WOULD MISS

  BATCHES    `aeve_edit` takes {file, batches, search_block, replace_block},
             where a batch is `(line - 1) // 50 + 1` -- the same formula
             `_symbol_map` and `aeve_read` use, so a label from one addresses
             the same region in the other. Every function is returned WITH its
             batch label, so the orchestrator can write the edit without
             re-reading the file to work out where it is.

  NO GUTTER  The source is returned RAW. An earlier draft prefixed every line
             with a marker and line number so the flagged lines were visible --
             and `search_block` must be verbatim file text, so that gutter
             would have been copied straight into it and every edit would have
             failed to match. The flagged line numbers go in the header
             instead, where a copy-paste cannot pick them up.

TIMING is collected per stage into `result["timing"]`, because the three stages
have wildly different costs (the corpus build is minutes on a cold repo; the
model calls are seconds) and a slow run is otherwise unattributable.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from typing import Dict, List, Optional

try:
    import litellm
except Exception:                                             # noqa: BLE001
    litellm = None

# c2e_web.py lives at the Aeve project root, like fuzzy_logic_search.
try:
    import c2e_web as W
except ModuleNotFoundError:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import c2e_web as W

try:
    from memory.logger import get_logger
    logger = get_logger(__name__)
except Exception:                                             # noqa: BLE001
    import logging
    logger = logging.getLogger(__name__)

_SHORTLIST_TIMEOUT = float(os.environ.get("AEVE_WEB_SHORTLIST_TIMEOUT", "60"))

#: Cost guard, not a quality one. Measured on ha_core: 15 of 20 cases sit under
#: 300 functions (~1,600 tokens); the tail runs to 2,768 (~26,000). Ordered by
#: score before cutting, so the cut is at least informed.
_MAX_FUNCS = int(os.environ.get("AEVE_WEB_MAX_FUNCS", "900"))

#: aeve_edit's batch size. Keep in lockstep with `_symbol_map` in executor.py.
_BATCH = 50


def batch_of(line_1based: int) -> int:
    return max(1, (line_1based - 1) // _BATCH + 1)


def batch_label(lo_1: int, hi_1: int) -> str:
    a, b = batch_of(lo_1), batch_of(hi_1)
    return f"batch{a}" if a == b else f"batch{a}-{b}"


_SHORTLIST_SYS = """\
A user reported a bug in a codebase. The search has already been narrowed to \
the component they named: every function listed below contains at least one \
line that could be the buggy one, and the buggy line is guaranteed to be inside \
one of them.

Return the functions most likely to CONTAIN the buggy line.

Use the directory and file names as evidence -- a path that cannot plausibly \
hold this bug is a reason to skip everything under it. The report describes an \
EFFECT the user can see; the bug is a small edit to a single line: a comparison \
flipped, a boundary off by one, a wrong dictionary key, a missing await, the \
wrong exception, an inverted return. Nobody has told you which. Infer it from \
the effect, then decide which function would perform that operation.

A line "dir/file.py: a, b, c" means those functions are in that file. The same \
function name can appear in several files; they are different functions.

Choose only from the list. Reply with JSON only, best first:
{"likely": ["dir/file.py::function", ...]}"""

# --------------------------------------------------------------------------- #
# 1. GENERATE -- no model
# --------------------------------------------------------------------------- #
_WEB_CACHE: Dict[str, object] = {}


def _web(root: str):
    """Build or reuse the token web for a root. Held per process.

    The build is the expensive stage -- 198s and ~22MB of pickle for ha_core's
    10,079 files -- and `c2e_web` already caches it to disk keyed on the corpus
    signature, so a second process is a load rather than a build. This dict
    stops even that repeating inside one server process.
    """
    key = os.path.abspath(root)
    web = _WEB_CACHE.get(key)
    if web is None:
        import code2english as c2e
        files = c2e.walk_python(root, skip_tests=True)
        web = W.Web().build(files, cooc=False, token_scope=False)
        _WEB_CACHE[key] = web
    return web


def _expand_terms(words, web, extra=None, cap: int = 32):
    """Widen the symptom's words using the PROJECT'S OWN swapper.

    `thinking/synonyms.expand` is already here and already does the right
    thing: thesaurus + WordNet fragments, filtered by `repo_vocab` so only
    fragments that occur as identifiers in THIS repo survive. That sense filter
    is what makes it safe -- an unfiltered WordNet expansion was measured on
    this corpus and the noise matched the targets.

    `hints` and `area` from the tool call are folded in here too. They are the
    user pointing at something, and a locator that ignores them is throwing
    away the only free evidence it gets.
    """
    seed = list(dict.fromkeys(list(words) + [str(x).lower()
                                             for x in (extra or []) if x]))
    try:
        from thinking import synonyms
        vocab = set(web.vocab)
        more = synonyms.expand(seed, repo_vocab=vocab, max_terms=cap)
    except Exception as ex:                                   # noqa: BLE001
        logger.debug("web_locator: synonym expansion unavailable (%s)", ex)
        more = set()
    return list(dict.fromkeys(seed + sorted(more))), sorted(more)


def candidate_functions(root: str, symptom: str, hop: float = 0.5,
                        max_funcs: int = _MAX_FUNCS,
                        extra_terms=None, expand: bool = True):
    """symptom -> ({"rel::name": {...}}, scope words, files in scope, timing)

    Module-level lines are dropped: they have no enclosing function, they are
    ~20% of the pool, and there is nothing to build a fix prompt around. That
    is a real hole -- a bug in a module-level table is invisible to this lane
    -- and it is stated rather than hidden.
    """
    t = {}
    t0 = time.perf_counter()
    web = _web(root)
    t["web_build_or_load"] = time.perf_counter() - t0

    t0 = time.perf_counter()
    words = W.english_words(symptom)
    added = []
    if expand or extra_terms:
        words, added = _expand_terms(words, web, extra_terms) if expand else (
            list(dict.fromkeys(list(words) + [str(x).lower()
                                              for x in extra_terms])), [])
    # SCOPE FROM THE SYMPTOM ONLY. The expansion widens what LANDS, never what
    # is in scope: a synonym that happens to match a directory name would drag
    # in a whole unrelated component, and scope is the one thing measured to be
    # worth keeping tight.
    only, named = web.scope_of(W.english_words(symptom), symptom=symptom)
    landed = web.land_english(words, only=only or None, hop=hop)
    t["scope_and_land"] = time.perf_counter() - t0
    t["terms"] = len(words)
    t["terms_added"] = len(added)

    t0 = time.perf_counter()
    hits = web.compose(landed, only=only or None, n=10 ** 7, run=8, min_hit=1)
    t["generate_lines"] = time.perf_counter() - t0

    t0 = time.perf_counter()
    funcs: Dict[str, Dict] = {}
    for sc, _w, _odd, _why, fi, li, _nh in hits:
        fn = web.func_of(fi).get(li, "")
        if not fn:
            continue
        rel = os.path.relpath(web.files[fi], root).replace(os.sep, "/")
        e = funcs.setdefault(f"{rel}::{fn}",
                             {"fi": fi, "path": web.files[fi], "rel": rel,
                              "name": fn, "score": 0.0, "lines": []})
        e["score"] += sc
        e["lines"].append(li)
    for e in funcs.values():
        m = web.func_of(e["fi"])
        lo, hi = min(e["lines"]), max(e["lines"])
        while lo > 0 and m.get(lo - 1) == e["name"]:
            lo -= 1
        while m.get(hi + 1) == e["name"]:
            hi += 1
        e["lo"], e["hi"] = lo, hi
    if len(funcs) > max_funcs:
        keep = sorted(funcs, key=lambda k: -funcs[k]["score"])[:max_funcs]
        funcs = {k: funcs[k] for k in keep}
        logger.info("web_locator: pool capped to %d functions", max_funcs)
    t["collapse_to_functions"] = time.perf_counter() - t0
    t["candidate_lines"] = len(hits)
    return funcs, sorted(named), (len(only) or len(web.files)), t


def render_shortlist(funcs) -> str:
    """One line per file. No JSON -- measured at 23-29% of the payload for
    nothing -- and no name deduplication, which was tried and made it WORSE:
    a path is written once per file here, so inverting to name->files pays a
    ~40 char path per occurrence to save a ~29 char name."""
    byf: Dict[str, List[str]] = {}
    for e in funcs.values():
        byf.setdefault(e["rel"], []).append(e["name"])
    return "\n".join(f"{p}: {', '.join(sorted(set(v)))}"
                     for p, v in sorted(byf.items()))


def render_source(funcs, keys, max_lines: int = 160) -> str:
    """The chosen functions' RAW source, with the metadata in the header.

    Raw is the point. `search_block` has to match the file byte for byte, so
    anything decorating the lines -- a line-number gutter, a `>` marker -- gets
    copied into the model's `search_block` and every edit then fails to apply.
    The flagged lines and the batch label live in the header instead, where a
    copy-paste cannot pick them up.
    """
    out = []
    for k in keys:
        e = funcs.get(k)
        if not e:
            continue
        try:
            src = open(e["path"], encoding="utf-8",
                       errors="replace").read().splitlines()
        except OSError:
            continue
        lo = e["lo"]
        hi = min(e["hi"], lo + max_lines - 1, len(src) - 1)
        flagged = sorted(i + 1 for i in set(e["lines"]) if lo <= i <= hi)
        out.append(
            f"### {e['rel']}::{e['name']}\n"
            f"# lines {lo + 1}-{hi + 1}   {batch_label(lo + 1, hi + 1)}\n"
            f"# retriever flagged line(s): "
            f"{', '.join(str(x) for x in flagged[:12]) or 'none'}\n"
            + "\n".join(src[lo:hi + 1]))
    return "\n\n".join(out)


# --------------------------------------------------------------------------- #
# the two model calls
# --------------------------------------------------------------------------- #
async def _ask(model, system, user, timeout, max_tokens=900):
    if litellm is None:
        return None, {}, 0.0
    t0 = time.perf_counter()
    try:
        resp = await asyncio.wait_for(litellm.acompletion(
            model=model,
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": user}],
            max_tokens=max_tokens), timeout=timeout)
    except Exception as ex:                                   # noqa: BLE001
        logger.warning("web_locator: %s call failed (%s)", model, ex)
        return None, {}, time.perf_counter() - t0
    dt = time.perf_counter() - t0
    txt = (resp.choices[0].message.content or "").strip()
    u = getattr(resp, "usage", None)
    tok = {"in": int(getattr(u, "prompt_tokens", 0) or 0),
           "out": int(getattr(u, "completion_tokens", 0) or 0)}
    a, b = txt.find("{"), txt.rfind("}")
    if a < 0 or b < a:
        return None, tok, dt
    try:
        return json.loads(txt[a:b + 1]), tok, dt
    except Exception:                                         # noqa: BLE001
        return None, tok, dt


async def _shortlist(symptom, funcs, model, keep):
    body = f"REPORT\n{symptom}\n\nCANDIDATE FUNCTIONS\n{render_shortlist(funcs)}"
    got, tok, dt = await _ask(model, _SHORTLIST_SYS, body,
                              _SHORTLIST_TIMEOUT, max_tokens=400)
    picked = [k for k in (got or {}).get("likely", []) if k in funcs]
    if not picked:
        # NEVER RETURN NOTHING. Presence was paid for by the generate stage and
        # must not be thrown away by a flaky provider, so a failed shortlist
        # degrades to the structural order -- worse ranking, not no answer.
        picked = sorted(funcs, key=lambda k: -funcs[k]["score"])
        logger.info("web_locator: shortlist unusable; using structural order")
    return picked[:keep], tok, dt


# --------------------------------------------------------------------------- #
async def locate(root: str, symptom: str, shortlist_model: str,
                 keep: int = 5, hop: float = 0.5, max_lines: int = 160,
                 extra_terms=None, expand: bool = True,
                 with_source: bool = True) -> Dict:
    """Symptom in; the few functions that can contain the bug, with their source.

    ONE model call, on the FAST tier. The strong model that writes the fix is
    the orchestrator, and it already has this result in its context -- calling
    a second strong model here would pay for the same reasoning twice.
    """
    funcs, named, nfiles, timing = await asyncio.to_thread(
        candidate_functions, root, symptom, hop, _MAX_FUNCS,
        extra_terms, expand)
    result = {"functions": len(funcs), "scope": named, "files_in_scope": nfiles,
              "shortlist": [], "source": "", "timing": timing, "tokens": {}}
    if not funcs:
        return result

    picked, tok1, dt1 = await _shortlist(symptom, funcs, shortlist_model, keep)
    timing["shortlist_call"] = dt1
    result["tokens"]["shortlist"] = tok1
    result["shortlist"] = [
        {"function": k, "file": funcs[k]["rel"], "name": funcs[k]["name"],
         "lines": [funcs[k]["lo"] + 1, funcs[k]["hi"] + 1],
         "batches": batch_label(funcs[k]["lo"] + 1, funcs[k]["hi"] + 1),
         "candidate_lines": len(funcs[k]["lines"])} for k in picked]
    if not with_source:
        return result

    # The SOURCE, in the tool result. The orchestrator is about to write an
    # aeve_edit call and this is everything it needs to do that in the turn it
    # is already taking: raw text it can copy into `search_block`, the line
    # range, and the batch label. Making it call aeve_read for each function
    # instead would be `keep` extra tool round-trips, and a round-trip resends
    # the transcript -- k turns cost O(k^2) tokens.
    t0 = time.perf_counter()
    result["source"] = render_source(funcs, picked, max_lines=max_lines)
    timing["render_source"] = time.perf_counter() - t0
    return result


def format_timing(timing: Dict) -> str:
    """One line per stage, slowest first. The three stages differ by orders of
    magnitude -- a cold corpus build is minutes, the model calls are seconds --
    so a slow run is unattributable without this."""
    rows = [(k, v) for k, v in timing.items()
            if isinstance(v, float) and k != "candidate_lines"]
    rows.sort(key=lambda kv: -kv[1])
    total = sum(v for _k, v in rows)
    out = [f"  {k:24s} {v:7.2f}s  {100 * v / total if total else 0:4.0f}%"
           for k, v in rows]
    out.append(f"  {'TOTAL':24s} {total:7.2f}s")
    return "\n".join(out)


# --------------------------------------------------------------------------- #
# A/B: is the synonym expansion worth its cost?
# --------------------------------------------------------------------------- #
#: `synonyms.expand` was wired in because the project already had it and it has
#: the right shape (thesaurus + WordNet, filtered by `repo_vocab` so only
#: fragments this repo actually uses survive). That is an argument, not a
#: measurement, and an unfiltered WordNet expansion HAS been measured on this
#: corpus before -- the noise matched the targets.
#:
#: This runs the real `candidate_functions` over the planted cases with the
#: expansion on and off and reports the three things that could move:
#:
#:   PRESENT   is the target's function in the pool? If this ever drops, the
#:             expansion is buying nothing and costing answers -- it is the
#:             only number that can veto the feature.
#:   POOL      how many functions the shortlist has to read, i.e. the prompt
#:             the fast tier pays for.
#:   TIME      `scope_and_land` is 94% of local time on a warm cache, and the
#:             expansion lands more terms, so it lands more lines.
#:
#: No model is called. The case's file/line are read only to score, after the
#: pool exists.
def _ab(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="web_locator --ab")
    ap.add_argument("root")
    ap.add_argument("--cases", required=True)
    ap.add_argument("--style", default="vague")
    ap.add_argument("--hop", type=float, default=0.5)
    a = ap.parse_args(argv)

    cases = json.load(open(a.cases, encoding="utf-8"))
    cases = cases.get("cases", cases) if isinstance(cases, dict) else cases

    for expand in (False, True):
        present = 0
        pools, times, added = [], [], []
        print(f"\n=== expand={'ON ' if expand else 'OFF'} "
              f"{'(thesaurus + WordNet, filtered by repo vocab)' if expand else '(symptom words only)'}")
        for c in cases:
            sym = ((c.get("symptoms") or {}).get(a.style)
                   or c.get("symptom") or "")
            if not sym:
                continue
            funcs, _named, _nf, t = candidate_functions(
                a.root, sym, hop=a.hop, expand=expand)
            tf = (c.get("file") or "").replace(os.sep, "/")
            tq = (c.get("qname") or "").split(".")[-1]
            hit = f"{tf}::{tq}" in funcs
            present += hit
            pools.append(len(funcs))
            added.append(t.get("terms_added", 0))
            times.append(t.get("scope_and_land", 0.0) + t.get("generate_lines", 0.0))
            print(f"  {'IN ' if hit else 'OUT'}  {str(c.get('qname'))[:36]:38s} "
                  f"{len(funcs):5,} funcs  +{t.get('terms_added', 0):2} terms  "
                  f"{times[-1]:5.2f}s")
        n = len(pools) or 1
        pools.sort()
        print(f"  TARGET FUNCTION PRESENT  {present}/{n}")
        print(f"  POOL  median {pools[n // 2]:,}  total {sum(pools):,}")
        print(f"  TERMS ADDED  mean {sum(added) / n:.1f}")
        print(f"  LOCAL TIME   {sum(times):.1f}s total, {sum(times) / n:.2f}s per case")
    print("\n  Read it this way: if PRESENT is equal and the pool and the time "
          "are bigger, the expansion is pure cost and should default off.")
    return 0


if __name__ == "__main__":
    if "--ab" in sys.argv:
        av = [x for x in sys.argv[1:] if x != "--ab"]
        sys.exit(_ab(av))
    print(__doc__)
