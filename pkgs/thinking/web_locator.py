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
import collections
import json
import math
import os
import sys
import time
from typing import Dict, List, Optional

_STEM_CACHE = {}


def _stemmer():
    """The same stemmer `rig` uses, so a name hit here and a name hit there
    mean the same thing. Falls back to a crude suffix strip without nltk."""
    if "f" not in _STEM_CACHE:
        try:
            from nltk.stem.snowball import SnowballStemmer as _SB
            st = _SB("english")
            _STEM_CACHE["f"] = lambda w: st.stem(w) if w else w
        except Exception:                                       # noqa: BLE001
            def _f(w):
                for suf in ("ies", "es", "s", "ing", "ed"):
                    if len(w) > 4 and w.endswith(suf):
                        return w[: -len(suf)]
                return w
            _STEM_CACHE["f"] = _f
    return _STEM_CACHE["f"]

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


_EXPAND_SYS = """\
You are an expert software engineer mapping bug reports to codebase search terms.
The user is reporting a bug in a codebase.
Your job is to generate a list of 1-word code identifiers (variables, concepts, synonyms) \
that are likely used in the codebase to implement the features mentioned in the bug report.
For example, if the bug mentions 'logging in', you might output ['auth', 'session', 'token', 'login'].
If it mentions 'walking backwards', you might output ['direction', 'move', 'position', 'back', 'reverse'].
Do not include multi-word phrases. Include 10-20 highly relevant terms.

Call the submit_terms tool with an array of these 1-word search terms."""

_SHORTLIST_SYS = """\
A user reported a bug in a codebase. The search has already been narrowed to \
the component they named: every function listed below contains at least one \
line that could be the buggy one, and the buggy line is guaranteed to be inside \
one of them.

You must evaluate and rank ALL suspicious functions that could possibly be \
related to the bug. Order them strictly from MOST likely to LEAST likely. \
Do not drop candidates just because they are less likely; include all plausible suspects in ranked order.

CRITICAL INSTRUCTION TO PREVENT LAZINESS: 
You MUST output at least 5 functions in your `likely` array (or all functions if fewer than 5 were provided). Do NOT stop at 1 or 2 candidates. Force yourself to rank the top 5 to 10 most plausible functions even if you are highly confident in #1.

Use the directory and file names as evidence -- a path that cannot plausibly \
hold this bug is a reason to skip everything under it. The report describes an \
EFFECT the user can see; the bug is a small edit to a single line: a comparison \
flipped, a boundary off by one, a wrong dictionary key, a missing await, the \
wrong exception, an inverted return. Nobody has told you which. Infer it from \
the effect, then decide which function would perform that operation.

A line "dir/file.py: a, b, c" means those functions are in that file. The same \
function name can appear in several files; they are different functions.

Choose only from the list. Call the `submit_candidates` tool to submit your ranked array of suspicious functions."""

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
        #: EVERY LANGUAGE THE INDEXER CAN PARSE, NOT JUST PYTHON.
        #: `walk_python` collected `.py` while `polyglot_func_map` indexes
        #: eighteen languages, so a C++ bug in a fully-indexable repo never
        #: became a candidate at all. `filesel` reads the extension set off
        #: the indexer and drops debris (`.bak`, `.orig`, vendored trees) and
        #: whatever `.gitignore` already calls not-source.
        #: NO `walk_python` FALLBACK ANY MORE. It lived in `code2english`
        #: and collected `.py` only, so the fallback silently narrowed the
        #: corpus to one language -- the exact failure the comment above
        #: describes -- and it was reached by a bare `except` that also
        #: swallowed real errors in `filesel` itself. If the selector is
        #: broken, that is worth failing on.
        import filesel
        files = filesel.walk_source(root, skip_tests=True, verbose=True)

        #: THE INDEX IS THE WEB, when there is one.
        #:
        #: `Web.build` allocates every Counter, defaultdict and set the corpus
        #: implies -- 4.2 s and 206 MB for 344 files, 38 s on a real one. The
        #: Rust index holds the same 18 tables in a file that is mmapped in
        #: 0.07 ms and costs 9 MB, and `RustWeb` is a `Web` subclass whose
        #: attributes point at it, so all 51 methods are inherited unchanged.
        #: Verified attribute by attribute against a freshly built Python web:
        #: 18 of 18 identical, and `land_english` returns the same 578 tokens.
        #:
        #: This is NOT `c2e_rustload`, which did the opposite -- Rust analysed
        #: and Python rebuilt the dicts, ~15 s of Rust plus ~57 s of rebuild,
        #: turning a 38 s pure-Python build into 55 s. Nothing is rebuilt here.
        web = None
        try:
            import rust_compose, rust_web
            p = rust_compose.index_path(root)
            _tb = time.perf_counter()
            _built = False
            if not rust_compose.index_is_current(root, files):
                rust_compose.build_index(root, verbose=True)
                _built = True
            _tb = time.perf_counter() - _tb
            _to = time.perf_counter()
            if rust_compose.index_is_current(root, files):
                web = rust_web.open_web(p, root, files)
                _to = time.perf_counter() - _to
                if web is not None:
                    WEB_TIMING["index_build"] = _tb
                    WEB_TIMING["index_open"] = _to
                    print(f"  web: rust index ({len(web.files)} files, "
                          f"{len(web.lines):,} lines) -- "
                          f"{'built ' + format(_tb, '.1f') + 's' if _built else 'reused'}"
                          f", mapped in {_to * 1000:.0f}ms", flush=True)
        except ImportError:
            web = None
        if web is None:
            web = W.Web().build(files, cooc=False, token_scope=False)
        web._root = key                   # what it was built over
        _WEB_CACHE[key] = web
    return web


def _expand_terms(words, web, extra=None, cap: int = 32):
    """Delegates to `expand`, which owns both channels and their knobs.

    THIS USED TO BE A STUB that returned its input unchanged, with the real
    version assigned over it by `rig` at import time -- so expansion silently
    did nothing for any caller that had not imported `rig`. One module now, and
    it is imported, not patched.
    """
    import expand
    return expand.expand_terms(words, web, extra=extra, cap=cap,
                               stem=_stemmer())


#: WHERE THE CORPUS TIME WENT, kept across `_web`'s cache so the first
#: case can be told apart from the ones that reuse the web.
WEB_TIMING: Dict = {}

#: STAGES ANNOUNCE THEMSELVES WHEN THEY START.
#:
#: The timing breakdown is printed when a call FINISHES, which is no help at
#: all when the question is "what is it doing right now" -- a stage that takes
#: four minutes prints nothing for four minutes and looks hung. One line per
#: stage entered, with the seconds the previous one took, turns "stuck" into
#: "stuck in land_english". AEVE_TIMING=0 silences it.
_STAGE = {"t": None, "name": None}


def _stage(name=None):
    """Close the running stage, open `name`. Returns how long the last took."""
    import time as _t
    now = _t.perf_counter()
    dt = None
    if _STAGE["t"] is not None:
        dt = now - _STAGE["t"]
    if os.environ.get("AEVE_TIMING", "1") not in ("0", "", "no"):
        if _STAGE["name"] and dt is not None:
            print(f"     .. {_STAGE['name']} took {dt:.2f}s", flush=True)
        if name:
            print(f"  -> {name}", flush=True)
    _STAGE["t"] = now if name else None
    _STAGE["name"] = name
    return dt

_ROOT_SPELLINGS = {"", ".", "./", "root", "<root>", "/"}


def _files_under(web, root, dirs):
    """File indices inside any of `dirs`. "" / "." mean the repository ROOT --
    the loose files at the top level, not everything under it."""
    pref = tuple("" if str(d).strip() in _ROOT_SPELLINGS
                 else str(d).strip().replace("\\", "/").strip("/")
                 for d in (dirs or ()) if isinstance(d, str))
    out = set()
    for fi, path in enumerate(web.files):
        rel = os.path.relpath(path, root).replace(os.sep, "/")
        for d in pref:
            if (("/" not in rel) if d == "" else
                    (rel == d or rel.startswith(d + "/"))):
                out.add(fi)
                break
    return out


def _dir_prior(web, root, landed, weight, top=None):
    """A DIRECTORY PRIOR THE CORPUS COMPUTES FOR ITSELF.

    The scout's `dirs` asks a model to name folders from names alone, and
    measured on 20 planted defects it admitted the answer half the time --
    and pushing its weight up made things WORSE (rank 174 -> 240 -> 348 at
    2x, 3x, 5x), which is what weak evidence looks like when you shout it.

    The dictionary already holds the answer that guess was approximating:
    `post` says which files every identifier occurs in, and `landed` is the
    report already resolved into corpus identifiers. Sum the landed weight
    each directory receives, divided by how much of the corpus that directory
    is -- a folder that speaks the report's vocabulary AND is small is a
    strong prior; a folder that is merely large is not.

    Nothing here is named or tuned per project: the only inputs are the
    index and the query.
    """
    if not landed or weight <= 0:
        return {}
    n_f = max(1, len(web.files))
    dir_of, size = {}, collections.Counter()
    for fi, path in enumerate(web.files):
        d = os.path.dirname(os.path.relpath(path, root).replace(os.sep, "/"))
        dir_of[fi] = d
        size[d] += 1
    mass = collections.Counter()
    for tok, w in landed.items():
        posts = web.post.get(tok) or ()
        df = len({fi for fi, _li in posts})
        if not df:
            continue
        #: RARITY, NOT COUNT. An identifier in 400 files says nothing about
        #: where the bug is; one in three says a great deal. This is the same
        #: idf the name bonus uses, and it is the corpus's own number.
        idf = math.log(n_f / df)
        if idf <= 0:
            continue
        for d in {dir_of[fi] for fi, _li in posts}:
            mass[d] += w * idf
    if not mass:
        return {}
    #: PER FILE, so a 300-file folder cannot out-mass a 4-file one simply by
    #: existing. The prior is about density of evidence, not volume.
    dens = {d: m / max(1, size[d]) for d, m in mass.items()}
    hi = max(dens.values()) or 1.0
    order = sorted(dens, key=lambda d: -dens[d])
    if top:
        order = order[:int(top)]
    keep = {d: dens[d] / hi for d in order}
    #: A MULTIPLIER THAT ONLY GOES UP. Presence cannot move: a directory with
    #: no landed evidence scores exactly as before, so nothing that used to be
    #: admitted can be pushed out by a rescale of its competitors.
    return {fi: 1.0 + (weight - 1.0) * keep[dir_of[fi]]
            for fi in range(len(web.files)) if dir_of[fi] in keep}


def _prior_dirs(web, root, words, hop, top):
    """The densest directories the DICTIONARY names for this report.

    Same evidence as `_dir_prior` -- landed identifiers weighted by rarity,
    per file -- but returned as directory NAMES so they can be unioned with
    the scout's answer and searched, instead of only reweighting a search
    that already happened.

    Costs one extra whole-corpus landing. The scout's directories cost a
    model call and a round trip; this one cannot be wrong about whether a
    folder exists, and it cannot be wrong about whether the report's words
    are spoken there, because it read them.
    """
    landed = web.land_english(words, only=None, hop=hop)
    if not landed:
        return []
    n_f = max(1, len(web.files))
    dir_of, size = {}, collections.Counter()
    for fi, path in enumerate(web.files):
        d = os.path.dirname(os.path.relpath(path, root).replace(os.sep, "/"))
        dir_of[fi] = d
        size[d] += 1
    mass = collections.Counter()
    for tok, w in landed.items():
        posts = web.post.get(tok) or ()
        df = len({fi for fi, _li in posts})
        if not df:
            continue
        idf = math.log(n_f / df)
        if idf <= 0:
            continue
        for d in {dir_of[fi] for fi, _li in posts}:
            mass[d] += w * idf
    dens = {d: m / max(1, size[d]) for d, m in mass.items()}
    return sorted(dens, key=lambda d: -dens[d])[:int(top)]


def candidate_functions(root: str, symptom: str, hop: float = 0.5,
                        max_funcs: int = _MAX_FUNCS,
                        extra_terms=None, expand: bool = True,
                        dirs=None, prefer=None, prefer_w: float = 3.0,
                        scope_fallback: bool = None, dir_w: float = None,
                        prior_w: float = None, prior_top=None,
                        union_top=None, file_mul=None):
    """symptom -> ({"rel::name": {...}}, scope words, files in scope, timing)

    Module-level lines are dropped: they have no enclosing function, they are
    ~20% of the pool, and there is nothing to build a fix prompt around. That
    is a real hole -- a bug in a module-level table is invisible to this lane
    -- and it is stated rather than hidden.

    `dirs` IS THE MODEL'S DIRECTORY JUDGEMENT, AND IT OUTRANKS `scope_of`.

    `scope_of` takes the first word of the complaint that matches a path and
    treats it as the component. That is right when the user names the
    component -- "my habitica comes up empty" -- and every ha_core symptom is
    phrased that way. Real Discord and Reddit reports do not name it, and then
    an ordinary English word wins the slot. Measured on L2D, 20 blind
    symptoms, the words it chose were:

        loop, base, index, keyword, block, model, fix, check, provider,
        manager, home, init

    Each gated the search to one to seven files that could not hold the bug,
    and 13 of 20 targets were gone before ranking ran.

    `dirs` is the channel that was designed for this: a model is shown the
    DIRECTORY LISTING of the repo -- paths only, no file opened -- and says
    which directories could hold the bug. `dir_pick.py` is the deliberately
    dumb floor version of the same answer. When it is supplied:

      * the gate is the union of those directories;
      * if `scope_of` also named a component, the two are INTERSECTED, which
        is `select_only`'s rule -- a directory outside the named component
        cannot smuggle files back in;
      * but if that intersection is EMPTY the directories win outright, and
        the disagreement is recorded in `t["scope_overruled"]`. One word that
        happens to sit in a path is weaker evidence than a chooser that saw
        the whole listing, and an empty intersection is presence zero.

    `prefer` IS A BOOST, NOT A GATE, AND THE DIFFERENCE IS THE WHOLE POINT.

    `dirs` decides what can be found at all; `prefer` only decides what floats.
    It is a list of FILE names -- `linter.py`, `compiler.py` -- and every line
    in a matching file has its score multiplied by `prefer_w`. A wrong entry
    therefore costs rank and can never cost presence, which is why it may be
    guessed more freely than the gate.

    `select_only` has had this since the ha_core runs; the agent lane never
    did, so `dirs.json` carried a `prefer` field that nothing read.

    AN EMPTY ANSWER FROM THE CHOOSER IS AN ANSWER, AND IT IS NOT `scope_of`.

    `scope_fallback=False` says: the chooser ran and named NO directory, so
    search everything. Without it, an empty `dirs` list simply left `scope_of`
    in charge -- and `scope_of` latches onto the first word of the complaint
    that matches a path, which is the failure the directory channel exists to
    replace.

    Measured, flask-4045: "Raise error when blueprint name contains a dot"
    names no path and no module, and shares no word with `src/flask`, so the
    chooser returned []. `scope_of` then scoped the search to files that do
    not include `blueprints.py`, and `compose` returned ZERO lines from the
    target file -- which reads downstream as a seam failure and is nothing of
    the kind.

    With no `dirs` and no `prefer`, behaviour is exactly what it was.
        """
    #: WITH NO `dirs`, SCOPE FALLBACK IS THE DIFFERENCE BETWEEN THE WHOLE
    #: CORPUS AND ONE FILE. `scope_of` answering a single accidental path
    #: match produced a 3-candidate pool on a 1478-file repository. The
    #: default stays True for compatibility; `AEVE_WEB_SCOPE_FALLBACK=0` is
    #: how a caller asks for "search everything, rank it, exclude nothing".
    if scope_fallback is None:
        scope_fallback = bool(int(os.environ.get("AEVE_WEB_SCOPE_FALLBACK", "1")))
    t = {}
    t0 = time.perf_counter()
    web = _web(root)
    t["web_build_or_load"] = time.perf_counter() - t0

    t0 = time.perf_counter()
    words = W.english_words(symptom)
    added = []
    if expand or extra_terms:
        _stage("expand terms")
        _ts = time.perf_counter()
        words, added = _expand_terms(words, web, extra_terms) if expand else (
            list(dict.fromkeys(list(words) + [str(x).lower()
                                              for x in extra_terms])), [])
        t["expand_terms"] = time.perf_counter() - _ts
    # SCOPE FROM THE SYMPTOM ONLY. The expansion widens what LANDS, never what
    # is in scope: a synonym that happens to match a directory name would drag
    # in a whole unrelated component, and scope is the one thing measured to be
    # worth keeping tight.
    #: THE SCOUT AND THE DICTIONARY ANSWER THE SAME QUESTION FROM DIFFERENT
    #: EVIDENCE, SO SEARCH BOTH ANSWERS.
    #:
    #: The scout reads folder NAMES and is precise when it is right (9 of 20
    #: golds inside the top 100, against 6 for every whole-corpus variant) and
    #: absent when it is wrong (10 of 20 admitted at all). The dictionary reads
    #: the corpus and cannot be wrong about where the report's words are
    #: spoken, but its ranking is flatter. Unioning the two directory lists
    #: keeps a small scope -- which is what buys the precision -- without
    #: letting either source EXCLUDE what the other found.
    if union_top is None:
        union_top = int(os.environ.get("AEVE_WEB_UNION_TOP", "0") or 0)
    if union_top and dirs is not None:
        _pd = _prior_dirs(web, root, words, hop, union_top)
        t["union_prior_dirs"] = _pd
        dirs = list(dirs) + [d for d in _pd if d not in set(dirs or ())]
    #: SUB-TIMERS INSIDE `scope_and_land`.
    #:
    #: This file has said since it was written that `scope_and_land` is
    #: ~94% of local time, and it was reported as ONE number -- so the
    #: 94% was never attributable to a stage anyone could optimise. The
    #: three that matter are the file gate, the expander and the
    #: landing; they are different kinds of work and only one of them
    #: is O(codebase).
    _stage("file gate (scope_of)")
    _ts = time.perf_counter()
    only, named = web.scope_of(W.english_words(symptom), symptom=symptom)
    t["gate_scope_of"] = time.perf_counter() - _ts
    t["scope_overruled"] = False
    t["scope_dropped"] = False
    #: A GATE IS FATAL, A BONUS IS NOT -- AND `dirs` WAS THE LAST HARD GATE.
    #:
    #: Measured on 20 planted defects in a 1450-file corpus, the scout's
    #: directories admitted the answer in 10 of 20 cases: half the run was
    #: unwinnable before a single line was scored. Searching everything found
    #: 17 of 20 -- but deeper, and it LOST two cases the gate had at ranks 81
    #: and 125, because the ranker now has 1450 files to beat instead of 117.
    #:
    #: So the corpus stays whole and the scout's answer becomes a MULTIPLIER,
    #: the same shape `prefer` already has. A wrong directory now costs ranks
    #: instead of the case. `dir_w <= 0` keeps the historical gate.
    soft_dirs = None
    if dir_w is None:
        dir_w = float(os.environ.get("AEVE_WEB_DIR_W", "0") or 0)
    if dir_w > 0 and dirs:
        soft_dirs, dirs = list(dirs), None
        #: The chooser DID speak -- it just no longer excludes. One English
        #: word's accidental match against a path must not step in and
        #: re-narrow what the multiplier was meant to leave open.
        if only:
            t["scope_dropped"] = True
            t["scope_would_have_been"] = sorted(named)
        only, named = set(), set()
    if not dirs and not scope_fallback:
        # The chooser saw the listing and named nothing. That is "I do not
        # know", and the honest response to it is the whole corpus -- never
        # one English word's accidental match against a path.
        if only:
            t["scope_dropped"] = True
            t["scope_would_have_been"] = sorted(named)
        only, named = set(), set()
    if dirs:
        #: THE ROOT HAS TWO SPELLINGS AND THE GATE ONLY KNEW ONE.
        #:
        #: `_under` treats "" as the repository root. A model asked to name
        #: folders writes ".", which `.strip("/")` leaves as "." -- so the
        #: `elif` below looked for a directory literally named `.` and matched
        #: NOTHING. A chooser that correctly answered "the loose scripts at the
        #: top level" produced an empty gate, and every stage downstream then
        #: searched a corpus with the answer removed.
        #:
        #: Invisible on SWE-bench, where django, sympy and matplotlib keep all
        #: source under a package directory and nothing sits at the root.
        #: Measured on a repo with top-level scripts: the gate discarded the
        #: target file in 20 cases out of 20.
        _ROOT = {"", ".", "./", "root", "<root>", "/"}
        pref = tuple("" if d.strip() in _ROOT
                     else d.strip().replace("\\", "/").strip("/")
                     for d in dirs if isinstance(d, str))
        def _under(rel):
            for d in pref:
                # "" is the repository ROOT -- the loose scripts, not
                # everything. A chooser that says "root" means those files;
                # reading it as a prefix would match the whole corpus and
                # silently turn the gate off.
                if d == "":
                    if "/" not in rel:
                        return True
                elif rel == d or rel.startswith(d + "/"):
                    return True
            return False

        keep = {fi for fi, path in enumerate(web.files)
                if _under(os.path.relpath(path, root).replace(os.sep, "/"))}

        # THE GATE ALSO ADMITS WHATEVER THE SEARCH TERMS NAME BY FILE.
        #
        # The chooser reads a report and answers with directories, and it can
        # simply not make the connection: "the autofix pass skips the very
        # first line" was answered `codegen` (fix_grammars.py, patch_grammars,
        # smart_patcher, local_fix_store -- it read `autofix` as PATCHING) and
        # the bug was in `parser/linter.py`. Two rewrites of the prompt did not
        # move it: telling it to name every ambiguous directory, and making it
        # enumerate matching FILE names first. Both cost 25-40% pool and
        # recovered nothing. It is a semantic gap, not a prompt bug.
        #
        # But `linter` was already sitting in that report's search terms, and
        # `parser/linter.py` is right there in the listing. So any file whose
        # NAME carries one of the query terms brings its directory into the
        # gate. That is the same evidence the chooser had, applied
        # mechanically, and it cannot miss what it is looking straight at.
        #
        # >= 6 characters, because that is where it stops being noise:
        #   5  -> 20/20, and `model`, `parse`, `check`, `config` drag in
        #         half the repo
        #   6  -> 20/20, mean pool 112 functions
        #   7  -> 19/20, `linter` itself is gone
        # Test files are excluded: a planted defect is never in one.
        hint = {w for w in words if len(w) >= 6}
        if hint:
            for fi, path in enumerate(web.files):
                if fi in keep or web.is_test(fi):
                    continue
                rel = os.path.relpath(path, root).replace(os.sep, "/")
                base = os.path.basename(rel)
                base = base[:-3] if base.endswith(".py") else base
                if hint & {p.lower() for p in W.split_ident(base)}:
                    d = os.path.dirname(rel)
                    keep |= {j for j, q in enumerate(web.files)
                             if os.path.dirname(
                                 os.path.relpath(q, root).replace(os.sep, "/")) == d
                             and not web.is_test(j)}
            t["gate_name_hint"] = len(keep)
        if keep:
            # THE CHOOSER OUTRANKS THE WORD, AND NOT ONLY WHEN THEY DISAGREE
            # OUTRIGHT. Intersecting looked safer and cost two more cases:
            #
            #   "a word that's a keyword in another language ... errors out"
            #      dirs      -> parser, codegen
            #      scope_of  -> `keyword` -> codegen/keyword_manager.py, ONE
            #                   file, inside the gate, so the intersection
            #                   kept it and dropped parser/ entirely
            #   "always uses the wrong api provider ..."
            #      dirs      -> llm
            #      scope_of  -> `provider` -> llm/providers/*, dropping
            #                   llm/config.py where the choosing happens
            #
            # In both the narrowing was legal -- a strict subset of the gate --
            # and in both it removed the answer. One word of the complaint that
            # happens to match a path is not stronger evidence than a chooser
            # that read the whole listing, so when the chooser has spoken it IS
            # the gate. `scope_of`'s component is still reported; if it is
            # worth anything it belongs as a `prefer` boost inside the gate,
            # which is a measurement to run, not an assumption to bake in.
            t["scope_overruled"] = bool(only and not (only & keep))
            t["scope_narrowed_by"] = sorted(named) if only else []
            only = keep
    t["scope_files"] = len(only) if only else len(web.files)
    pmul = None
    if prefer:
        want = [str(x).strip().replace("\\", "/").lower()
                for x in prefer if str(x).strip()]
        #: THE GUESS IS ORDERED, SO THE WEIGHT MUST BE.
        #:
        #: A flat `prefer_w` for every named file makes the caller's first
        #: choice and its tenth exactly as loud. Measured: one correct file
        #: alone moved a target from absent to rank 269, and the SAME correct
        #: file inside a ten-file list moved it nowhere -- because the other
        #: nine included `_axes.py` and `figure.py`, hundreds of functions
        #: each, boosted just as hard.
        #:
        #: Asking for ten guesses is right -- a hit is worth two thousand ranks
        #: and a miss costs about a hundred -- but only if the list is read as
        #: a RANKING. The weight decays with position, so the tail stays a
        #: tie-breaker instead of becoming a second gate.
        #: TRUNCATE, DO NOT DECAY.
        #:
        #: Ten named files at a flat 3x boosted `_axes.py` and `figure.py` --
        #: hundreds of functions each -- exactly as hard as the two-hundred-line
        #: file that held the answer, and the target went nowhere. Decaying the
        #: weight by position did not fix it either (901 at decay 0.7, 0.25 and
        #: 0.1): a second-placed file cannot outrun a first-placed one that is
        #: five times larger, whatever fraction of the multiplier it keeps.
        #:
        #: What the boost is actually for is CONTRAST against the seven
        #: thousand files nobody named. So keep the multiplier flat and full,
        #: and cut the list short instead: every named file gets the whole 3x,
        #: and the tail of the guess gets nothing rather than a diluted share.
        #: The scout is still asked for ten -- a long list is cheap to produce
        #: and its order is information -- but only the head is spent here.
        #: TWO, MEASURED. One cannot reach a second-placed guess; three lets
        #: a large third file flood the pool past the answer.
        #:
        #:                 right file #2        right file #1
        #:     TOP=1         901  out             109  in
        #:     TOP=2         275  in              151  in
        #:     TOP=3         291  in              901  out
        #:
        #: Fitted on two cases, so it is a default and not a law -- but the
        #: mechanism either side of it is clear, and both neighbours fail.
        top = int(os.environ.get("AEVE_WEB_PREFER_TOP", "2"))
        want = want[:top] if top > 0 else want
        pmul = {}
        for fi, path in enumerate(web.files):
            rel = os.path.relpath(path, root).replace(os.sep, "/").lower()
            base = os.path.basename(rel)
            if any(w == base or w == rel or rel.endswith("/" + w) or
                   (len(w) > 3 and w in rel) for w in want):
                pmul[fi] = prefer_w
        t["prefer_files"] = len(pmul)
        if not pmul:
            pmul = None
    if soft_dirs:
        #: MAX, NOT PRODUCT. `prefer` and `dirs` are one reply from one model
        #: reading one report; a file it named twice is not two independent
        #: witnesses, and multiplying would hand 6x-9x to whatever the scout
        #: was most confident about -- which is a gate again, wearing a
        #: multiplier's clothes.
        dmul = {fi: dir_w for fi in _files_under(web, root, soft_dirs)}
        t["dir_files"] = len(dmul)
        t["dir_w"] = dir_w
        if dmul:
            if pmul is None:
                pmul = dmul
            else:
                for fi, w in dmul.items():
                    pmul[fi] = max(pmul.get(fi, 1.0), w)

    _stage("land_english (the seam -- walks the corpus)")
    _ts = time.perf_counter()
    landed = web.land_english(words, only=only or None, hop=hop)
    t["land_english"] = time.perf_counter() - _ts
    if prior_w is None:
        prior_w = float(os.environ.get("AEVE_WEB_PRIOR_W", "0") or 0)
    if prior_w > 0:
        if prior_top is None:
            prior_top = os.environ.get("AEVE_WEB_PRIOR_TOP") or 0
        dpm = _dir_prior(web, root, landed, prior_w, top=prior_top)
        t["prior_files"] = len(dpm)
        t["prior_w"] = prior_w
        if dpm:
            if pmul is None:
                pmul = dpm
            else:
                for fi, w in dpm.items():
                    pmul[fi] = max(pmul.get(fi, 1.0), w)
    #: A CALLER-SUPPLIED PER-FILE MULTIPLIER, combined by max with the
    #: others. `dirs` and `prior` are two answers to "which files are more
    #: likely"; a repository's history is a third, and it has no business
    #: being wired in as its own special case. Anything that can name files
    #: and a weight rides this channel. Keys may be repo-relative paths or
    #: file indices; paths are resolved here so callers need no `web`.
    if file_mul:
        fmul = {}
        rel2fi = None
        for k, w in file_mul.items():
            if isinstance(k, int):
                fi = k
            else:
                if rel2fi is None:
                    rel2fi = {os.path.relpath(p, root).replace(os.sep, "/"): i
                              for i, p in enumerate(web.files)}
                fi = rel2fi.get(str(k).replace(os.sep, "/"))
                if fi is None:
                    continue
            if w and w > 0:
                fmul[fi] = float(w)
        t["file_mul"] = len(fmul)
        if fmul:
            if pmul is None:
                pmul = fmul
            else:
                for fi, w in fmul.items():
                    pmul[fi] = max(pmul.get(fi, 1.0), w)
    t["scope_and_land"] = time.perf_counter() - t0
    t["terms"] = len(words)
    # `added is None` means the expander could not be imported at all, which is
    # a different thing from it finding nothing, and the two must not look the
    # same in the output.
    t["expand_ok"] = added is not None
    t["terms_added"] = len(added or [])

    t0 = time.perf_counter()
    #: PLAIN `compose`. THE RUST SCAN LIVES INSIDE IT.
    #:
    #: This called `rust_compose` here and fell back to `web.compose`, which
    #: was wrong twice over. It went AROUND `rig`'s wrapper -- the wrapper
    #: that applies the vocab linkers and `cohere`, folds STATE knobs into the
    #: call, and afterwards runs `rescore` and sets `STATE["_rows"]`,
    #: `STATE["_web"]` and `STATE["_n"]` -- so `rescore` silently stopped
    #: applying and `rig` died on `KeyError: '_web'`. And after a bad merge it
    #: ran BOTH: the Rust scan, then `web.compose` unconditionally, scanning
    #: the corpus twice per case and throwing the first result away.
    #:
    #: The fast path is in `c2e_web.Web.compose`, which is what `rig` wraps.
    #: Every caller keeps its wrapper and nothing here needs to know which
    #: scan ran; `rust_compose.LAST` records that for the diagnostic.
    #: THE SIZE OF THE QUESTION, BEFORE IT IS ASKED. The scan's cost is
    #: (lines in scope) x (landed tokens), and `land_english` can hand it
    #: anything from a few hundred tokens to `hop_contains`'s cap of 40,000.
    #: Printing it after the fact is no use when the question is why the scan
    #: has not come back.
    _stage(f"compose (the line scan): {len(landed):,} landed tokens, "
           f"{len(only) if only else len(web.files):,} files in scope")
    hits = web.compose(landed, only=only or None, n=10 ** 7, run=8,
                       min_hit=1, prefer=pmul)
    t["generate_lines"] = time.perf_counter() - t0

    t0 = time.perf_counter()

    def _scan_path():
        """Which scan produced `hits`, and why. `web_locator` no longer
        decides that -- `c2e_web.Web.compose` does -- so ask the module
        that made the call rather than a key nothing sets any more."""
        try:
            import rust_compose
            r = rust_compose.LAST
            if not r:
                return "python (rust never asked)"
            return f"{r.path} ({r.why})" if r.why else r.path
        except Exception:                             # noqa: BLE001
            return "?"

    dropped = {"no_func": 0}

    def _collapse(hit_rows):
        """lines -> the enclosing functions they belong to."""
        out: Dict[str, Dict] = {}
        for sc, _w, _odd, _why, fi, li, _nh in hit_rows:
            fn = web.func_of(fi).get(li, "")
            if not fn:
                dropped["no_func"] += 1
                continue
            rel = os.path.relpath(web.files[fi], root).replace(os.sep, "/")
            e = out.setdefault(f"{rel}::{fn}",
                               {"fi": fi, "path": web.files[fi], "rel": rel,
                                "name": fn, "score": 0.0, "peak": 0.0,
                                "lines": []})
            e["score"] += sc
            #: THE BEST SINGLE LINE, KEPT ALONGSIDE THE SUM. They answer
            #: different questions and only one of them belongs in a cap --
            #: see the note on `max_funcs` below.
            e["peak"] = max(e["peak"], sc)
            e["lines"].append(li)
            if sc > 1e-9:
                e["n_real"] = e.get("n_real", 0) + 1
        return out

    _stage("collapse to functions")
    funcs: Dict[str, Dict] = _collapse(hits)
    #: A FUNCTION'S SCORE IS 88% A COUNT OF ITS OWN LINES. Measured:
    #: corr(function score, number of qualifying lines) = 0.881, and the
    #: 198-line `run` topped a list because it was the longest. Dividing by
    #: sqrt(lines that scored) is the usual middle between summing (longest
    #: wins) and averaging (a one-line function with one lucky token wins).
    #: Measured on L2D, 20 planted bugs, target file's rank in the pool:
    #: median 4.5 -> 3.5, top-10 13 -> 15, top-20 16 -> 18. Only lines that
    #: actually scored count -- `min_hit=1` admits a line on a floor token at
    #: 0.00, and dividing a 56-line table by sqrt(56) for two real lines sank
    #: it from 66 to 146. Ordering only; presence cannot move.
    fp = float(os.environ.get("AEVE_WEB_FUNC_P", "0.5") or 0)
    if fp:
        for e in funcs.values():
            n = max(1, e.get("n_real", 0)) ** fp
            e["score"] /= n
            e["peak"] /= n
    t["pool_scoped"] = len(funcs)
    t["rows"] = len(hits)
    t["rows_no_func"] = dropped["no_func"]
    _stage(None)
    for _k, _v in WEB_TIMING.items():
        t.setdefault(_k, _v)
    if os.environ.get("AEVE_TIMING", "1") not in ("0", "", "no"):
        #: WHERE THE SECONDS WENT, EVERY CALL.
        #:
        #: `format_timing` has existed since the beginning and was never
        #: called on this path, so a slow run was unattributable -- the
        #: only number anyone saw was the harness's wall clock. Set
        #: AEVE_TIMING=0 to silence it.
        try:
            print("  --- where the time went ---\n"
                  + format_timing(t), flush=True)
        except Exception:                                 # noqa: BLE001
            pass

    if not funcs:
        #: AN EMPTY POOL IS A FAILURE AND HAS TO SAY SO.
        #:
        #: `rig` records a miss as rank `len(keys) + 1`, which is 1
        #: when the pool is empty -- the best possible rank. A run
        #: that found NOTHING therefore prints as one that found
        #: everything at rank 1, and 44 cases went by looking perfect.
        #: These three numbers separate the three ways it happens:
        #: nothing landed, nothing scored, or everything scored at
        #: module level and was dropped for having no enclosing def.
        #: A DIAGNOSTIC MUST NOT BE ABLE TO KILL THE RUN IT DIAGNOSES.
        try:
            print(f"  !! EMPTY POOL: {len(landed)} landed, "
                  f"{len(hits)} scored lines, "
                  f"{dropped['no_func']} dropped as module-level, "
                  f"scan={_scan_path()}", flush=True)
            #: "DROPPED AS MODULE-LEVEL" IS TWO DIFFERENT FAULTS.
            #:
            #: Either the code really is at module level, or `func_of` could
            #: not build a map for that file at all -- an unreadable path, a
            #: language with no query file, a parser that returned nothing.
            #: Every line then maps to "" and both faults print the same
            #: number. So: how many files were involved, how many produced an
            #: EMPTY map, and one that did, with whether it is on disk.
            if dropped["no_func"]:
                _fis = {r[4] for r in hits}
                _empty = [fi for fi in _fis if not web.func_of(fi)]
                print(f"     over {len(_fis)} files; {len(_empty)} of them "
                      f"produced NO line->function map at all", flush=True)
                if _empty:
                    _p = web.files[_empty[0]]
                    print(f"     e.g. {_p!r}  exists={os.path.isfile(_p)}",
                          flush=True)
                elif _fis:
                    _fi = sorted(_fis)[0]
                    _m = web.func_of(_fi)
                    _ls = sorted(r[5] for r in hits if r[4] == _fi)[:5]
                    print(f"     maps exist, so the LINE NUMBERS disagree: "
                          f"{web.files[_fi]!r} maps "
                          f"{min(_m, default='-')}..{max(_m, default='-')}, "
                          f"scan returned {_ls}", flush=True)
        except Exception as _ex:                          # noqa: BLE001
            print(f"  !! EMPTY POOL (diagnostic failed: {_ex})",
                  flush=True)

    #: THE DEFINITION'S OWN NAME IS EVIDENCE, AND IT HAS TO COUNT BEFORE THE CAP.
    #:
    #: The gate above already does this for FILES -- a query word matching a
    #: file name admits its directory. There was no equivalent for FUNCTIONS,
    #: and `_collapse` blindly sums line scores, so naming the answer outright
    #: was worth less than a long function that mentions `self` a lot.
    #:
    #: `rig` applies exactly this multiplier (`name_w`) -- but downstream, to
    #: the candidates that ALREADY SURVIVED `max_funcs`. A function killed by
    #: the cap never receives the bonus that would have saved it. Measured on
    #: SWE-bench Lite held-out, that is not theoretical:
    #:
    #:   _encoders.py::_transform   cut by 0.035 of score, `transform` in the report
    #:   colors.py::autoscale       rank 2684, `autoscale` verbatim in the report
    #:   blockmatrix.py::blocks     rank 803,  `blocks` verbatim in the report
    #:
    #: MULTIPLIES, AND ONLY UPWARD. Presence cannot move: a function with no
    #: name hit is scored exactly as before, so nothing that used to be
    #: admitted can be pushed out by a rescale of its own competitors -- only
    #: by one that genuinely carries this evidence.
    nw = float(os.environ.get("AEVE_WEB_NAME_W", "2.0"))
    if nw:
        _stem = _stemmer()
        qs = {_stem(str(w).lower()) for w in words if w}
        _iv = getattr(web, "idf", None)
        if callable(_iv):
            _idf = lambda p: max(0.0, min(1.0, float(_iv(p)) / 12.0))   # noqa: E731
        elif isinstance(_iv, dict):
            _mx = max(_iv.values()) or 1.0
            _idf = lambda p: max(0.0, min(1.0, float(_iv.get(p, _mx)) / _mx))  # noqa: E731
        else:
            _idf = lambda p: 1.0                                 # noqa: E731
        for e in funcs.values():
            nm = str(e["name"]).lstrip("_")
            if not nm:
                continue
            pieces = {_stem(p.lower()) for p in W.split_ident(nm)} | {_stem(nm.lower())}
            #: WEIGHTED BY RARITY, NOT COUNTED.
            #:
            #: A flat count boosted 3,824 of 5,824 candidates -- two thirds of
            #: the repository -- because a hundred query stems and a code
            #: vocabulary share a lot of English. A multiplier that nearly
            #: everything receives is not evidence, it is a rescale.
            #:
            #: `web.idf` is the corpus's own answer to how much a token
            #: narrows it: matching `lowlinks` is worth a great deal and
            #: matching `get` almost nothing, and neither number was typed by
            #: anyone.
            hit = sum(_idf(p) for p in (qs & pieces))
            if hit > 0:
                m = 1.0 + nw * hit
                e["score"] *= m
                e["peak"] = e.get("peak", 0.0) * m
                e["_nb"] = hit
        n_b = sum(1 for e in funcs.values() if e.get("_nb"))
        t["name_boosted"] = n_b
        if os.environ.get("AEVE_WEB_DEBUG"):
            print(f"  [name] query stems {len(qs)}, boosted {n_b} "
                  f"of {len(funcs)} candidates", file=sys.stderr, flush=True)
    for e in funcs.values():
        m = web.func_of(e["fi"])
        lo, hi = min(e["lines"]), max(e["lines"])
        while lo > 0 and m.get(lo - 1) == e["name"]:
            lo -= 1
        while m.get(hi + 1) == e["name"]:
            hi += 1
        e["lo"], e["hi"] = lo, hi
    if len(funcs) > max_funcs:
        # Scoped candidates survive the cap first -- the widening must never
        # push out something the named component actually produced.
        #
        #: THE CAP IS ADMISSION, AND ADMISSION MUST NOT BE LENGTH-PROPORTIONAL.
        #:
        #: `score` is the SUM over a function's matching lines, so a long
        #: function accumulates simply by being long. Ordering by the sum is a
        #: defensible opinion -- "how much of this function does the report
        #: explain" -- but using it to decide who EXISTS is not, because a
        #: short function has no way to compete and nothing downstream can
        #: recover something that was never a candidate.
        #:
        #: Measured on SWE-bench Lite held-out: three of fourteen cases were
        #: lost here, all with the target's file already in scope --
        #:
        #:   blockmatrix.py::blocks     @property, body one line
        #:   colors.py::autoscale       body three lines
        #:   _encoders.py::_transform   body 23 lines
        #:
        #: and two of the three have the function's NAME written verbatim in
        #: the issue text. The word was there, the function was named it, and
        #: it still lost to 900 functions that matched in more places.
        #:
        #: So admission goes by PEAK -- the best single line -- which asks
        #: "does this function contain one line the report explains", the
        #: question a one-line property can actually answer. The sum is
        #: untouched and still orders everything that got in.
        #: DEFAULT STAYS `sum`. Measured on the three lost cases, peak helps
        #: two (461 vs 803, 916 vs 989) and hurts the third (3688 vs
        #: 2684). A wash is not a reason to change the engine.
        by = os.environ.get("AEVE_WEB_CAP_BY", "sum")
        key = (lambda k: -funcs[k].get("peak", funcs[k]["score"])) \
            if by == "peak" else (lambda k: -funcs[k]["score"])
        keep = sorted(funcs, key=key)[:max_funcs]
        funcs = {k: funcs[k] for k in keep}
        logger.info("web_locator: pool capped to %d functions by %s",
                    max_funcs, by)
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
        
    tools = [{
        "type": "function",
        "function": {
            "name": "submit_candidates",
            "description": "Submit a ranked array of suspicious functions.",
            "parameters": {
                "type": "object",
                "properties": {
                    "likely": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Ranked array of suspicious functions, best first. You must include at least 5 items if available."
                    }
                },
                "required": ["likely"]
            }
        }
    }]
    
    t0 = time.perf_counter()
    try:
        resp = await asyncio.wait_for(litellm.acompletion(
            model=model,
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": user}],
            tools=tools,
            tool_choice={"type": "function", "function": {"name": "submit_candidates"}},
            max_tokens=max_tokens), timeout=timeout)
    except Exception as ex:
        logger.warning("web_locator: %s call failed (%s)", model, ex)
        return None, {}, time.perf_counter() - t0
        
    dt = time.perf_counter() - t0
    u = getattr(resp, "usage", None)
    tok = {"in": int(getattr(u, "prompt_tokens", 0) or 0),
           "out": int(getattr(u, "completion_tokens", 0) or 0)}
           
    msg = resp.choices[0].message
    if getattr(msg, "tool_calls", None):
        try:
            return json.loads(msg.tool_calls[0].function.arguments), tok, dt
        except Exception:
            pass

    txt = (msg.content or "").strip()
    a, b = txt.find("{"), txt.rfind("}")
    if a < 0 or b < a:
        return None, tok, dt
    try:
        return json.loads(txt[a:b + 1]), tok, dt
    except Exception:
        return None, tok, dt


async def _llm_expand_query(symptom, model):
    if litellm is None:
        return []
        
    tools = [{
        "type": "function",
        "function": {
            "name": "submit_terms",
            "description": "Submit an array of 1-word search terms.",
            "parameters": {
                "type": "object",
                "properties": {
                    "terms": {
                        "type": "array",
                        "items": {"type": "string"}
                    }
                },
                "required": ["terms"]
            }
        }
    }]
    
    try:
        resp = await asyncio.wait_for(litellm.acompletion(
            model=model,
            messages=[{"role": "system", "content": _EXPAND_SYS},
                      {"role": "user", "content": f"SYMPTOM:\n{symptom}"}],
            tools=tools,
            tool_choice={"type": "function", "function": {"name": "submit_terms"}},
            max_tokens=200), timeout=30.0)
            
        msg = resp.choices[0].message
        if getattr(msg, "tool_calls", None):
            import json
            args = json.loads(msg.tool_calls[0].function.arguments)
            return args.get("terms", [])
    except Exception as ex:
        logger.warning("web_locator: LLM expansion failed (%s)", ex)
    return []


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
    """Symptom in; the few functions that can contain the bug, with their source."""
    
    t0_llm = time.perf_counter()
    llm_extra_terms = []
    if expand:
        llm_extra_terms = await _llm_expand_query(symptom, shortlist_model)
    
    combined_extra = list(extra_terms or []) + llm_extra_terms

    funcs, named, nfiles, timing = await asyncio.to_thread(
        candidate_functions, root, symptom, hop, _MAX_FUNCS,
        combined_extra, expand)
        
    timing["llm_expand_call"] = time.perf_counter() - t0_llm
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


#: Which stages sit INSIDE which. A nested stage is shown indented under its
#: parent and left out of the total -- summing both double-counts, which is
#: how a breakdown ends up reporting 11.64s for a 5.97s call.
_NESTED = {
    "gate_scope_of": "scope_and_land",
    "expand_terms": "scope_and_land",
    "land_english": "scope_and_land",
    "index_build": "web_build_or_load",
    "index_open": "web_build_or_load",
}


def format_timing(timing: Dict) -> str:
    """One line per stage, slowest first, children under their parent.

    The stages differ by orders of magnitude -- a cold corpus build is
    minutes, the model calls are seconds -- so a slow run is unattributable
    without this.
    """
    rows = [(k, v) for k, v in timing.items()
            if isinstance(v, float) and k != "candidate_lines"]
    top = sorted((kv for kv in rows if kv[0] not in _NESTED),
                 key=lambda kv: -kv[1])
    kids = {}
    for k, v in rows:
        if k in _NESTED:
            kids.setdefault(_NESTED[k], []).append((k, v))
    total = sum(v for _k, v in top)
    out = []
    for k, v in top:
        out.append(f"  {k:24s} {v:7.2f}s  "
                   f"{100 * v / total if total else 0:4.0f}%")
        for ck, cv in sorted(kids.get(k, ()), key=lambda kv: -kv[1]):
            out.append(f"    {ck:22s} {cv:7.2f}s  "
                       f"{100 * cv / v if v else 0:4.0f}% of it")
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
