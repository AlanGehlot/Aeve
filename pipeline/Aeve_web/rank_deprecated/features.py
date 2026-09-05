"""features -- run the real pipeline once and cache what tuning needs.

WHAT THIS REPLACES

`raw_scores_massive.json` was 1.3 GB for 345 cases, and three separate reasons
made it that size, none of them the data:

  * `llm_paths` was stored ONCE PER CANDIDATE. It is identical for every
    candidate in a case, so up to 100 copies per case survived to disk.
  * paths were stored as raw Python objects, then re-parsed and re-aligned on
    every single tuner evaluation.
  * unbounded substitution made individual operands enormous.

What tuning actually needs is integers: the alignment counts. Those are
computed once here and stored as a deduplicated table -- most (guess path,
candidate path) pairs produce one of a few thousand distinct count vectors, so
the pairs become an index into that table.

TWO RIGGINGS ARE REMOVED, AND THEIR COST IS MEASURED INSTEAD OF HIDDEN

  NO ORACLE INJECTION.  `pipeline_massive.py` inserted the target with
  `score 0.0` whenever retrieval had missed it, which made presence 100% by
  construction and turned every reported Hit@k into "given the answer was in
  the pool". Here a case whose target was not retrieved is KEPT, with
  `has_target = False`, and it counts as a miss in every metric. `--oracle`
  restores the old behaviour explicitly, for when you want to isolate the
  ranker and say so.

  NO DENOMINATOR SHRINKING.  A case with an empty candidate pool used to
  vanish during serialisation, and the tuner then divided by the number of
  cases that survived. Here every case appears in `case_*` arrays whatever
  happened to it.

The retrieval cap is a real filter and is reported like one: `present_raw` is
whether retrieval found the target at all, `present_capped` is whether it
survived the top-N cut. If those differ, the cap is costing answers and that is
a fact about the cap, not about the ranker.
"""
from __future__ import annotations

import argparse
import ast
import difflib
import json
import os
import sys
import time
from typing import Dict, List

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
#: `rank/` lives inside `Aeve_web/`, and `web_locator` -- the whole of phase 1 --
#: lives in the parent. Running this as a script puts only `rank/` on the path,
#: so without this the retrieval import fails with ModuleNotFoundError no matter
#: what the working directory is. Both go on, parent LAST so a name defined in
#: `rank/` always wins.
sys.path.insert(0, _HERE)
sys.path.insert(1, os.path.dirname(_HERE))
sys.path.insert(2, os.getcwd())

import align as A                                             # noqa: E402
import flow_schema as FS                                      # noqa: E402
import symbolic as S                                          # noqa: E402
from errors import DataError, FlowError, Tally, require       # noqa: E402

#: Bumped whenever the feature vocabulary or the extraction changes. A cache
#: written by a different version is refused rather than silently mixed --
#: the tuner would otherwise fit weights to a vocabulary that no longer exists.
CACHE_VERSION = 4


def _hms(sec):
    sec = int(max(0, sec))
    return (f"{sec // 3600}h{(sec % 3600) // 60:02d}m" if sec >= 3600
            else f"{sec // 60}m{sec % 60:02d}s" if sec >= 60 else f"{sec}s")


class FunctionSource:
    """path -> {function name: [paths]}, parsed once per file.

    The old pipelines re-read and re-parsed the file for every candidate, and
    `pipeline_3_layers` did it twice per candidate (once for the CFG, once for
    the DFG).
    """

    def __init__(self):
        self._files: Dict[str, Dict[str, list]] = {}
        self._classes: Dict[str, set] = {}
        self.parsed = 0
        #: A repository legitimately contains files that do not parse, so this
        #: is counted rather than raised -- but it is counted, and the caller
        #: enforces a tolerance. Silently returning [] for 40% of a corpus is
        #: how a structural layer goes quiet without anyone noticing.
        self.unparsed = Tally(
            "corpus files that do not parse", limit=0.05,
            hint="Check the language, the directory and the checkout: this "
                 "many unparseable files means the corpus is not what the "
                 "run thinks it is.")
        self.missing_fn = Tally(
            "candidate functions not found in their file", limit=0.10,
            hint="The retrieval layer named functions that are not there. "
                 "Usually a stale corpus cache against a changed checkout.")
        #: NOT AN ERROR, AND IT USED TO BE COUNTED AS ONE.
        #:
        #: `web.func_of` returns the innermost def OR CLASS a line sits in, so
        #: a line in a class body -- an attribute, a docstring, a decorator --
        #: comes back as `file::ClassName`. That is a real candidate; it simply
        #: has no function to align against. It was landing in `missing_fn`,
        #: which reads as "your corpus cache is stale", and on a widened pool
        #: it pushed that tally over its tolerance and REFUSED the run.
        self.class_scope = Tally(
            "candidates whose enclosing scope is a class body", limit=1.0,
            hint="These score on the lexical and name layers only -- there "
                 "are no execution paths in a class body to align.")

    def of(self, path: str, name: str):
        by_name = self._files.get(path)
        if by_name is None:
            by_name = {}
            try:
                src = open(path, encoding="utf-8", errors="replace").read()
                tree = ast.parse(src)
                self.parsed += 1
                self._classes[path] = {n.name for n in ast.walk(tree)
                                       if isinstance(n, ast.ClassDef)}
                for node in ast.walk(tree):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        # First definition wins. Two functions can share a name
                        # in one file (a method and a module function); the
                        # candidate key cannot tell them apart either, so
                        # picking consistently beats picking the last one.
                        by_name.setdefault(node.name, node)
                self.unparsed.seen(True)
            except SyntaxError as ex:
                self.unparsed.seen(False, f"{os.path.basename(path)}: {ex}")
            except OSError as ex:
                self.unparsed.seen(False, f"{os.path.basename(path)}: {ex}")
            self._files[path] = by_name
        node = by_name.get(name)
        if node is None:
            if name in self._classes.get(path, ()):
                self.class_scope.seen(False, f"{os.path.basename(path)}::{name}")
                return []
            self.missing_fn.seen(False, f"{os.path.basename(path)}::{name}")
            return []
        self.class_scope.seen(True)
        self.missing_fn.seen(True)
        if not isinstance(node, list):
            by_name[name] = S.paths_of_function(node)
        return by_name[name]


def name_similarity(guessed: List[str], name: str) -> float:
    best = 0.0
    for g in guessed or ():
        r = difflib.SequenceMatcher(None, str(g).lower(), name.lower()).ratio()
        if r > best:
            best = r
    return best


def _preprocess_llm_code(code: str) -> str:
    """LEGACY ONLY. The `flow_pseudo_code` format, reachable with
    --legacy-intents.

    It is off by default because it is the format that produced 345 identical
    stubs: free-form code goes through a wildcard substitution, a layout guess
    and `ast.parse`, and a reply that says nothing still yields a short valid
    path. `flow_schema` replaces it with an enumerated, validated operation
    list. `%name%` becomes an identifier so the body still parses."""
    import re
    if not code:
        return ""
    lines = [l for l in code.split("\n") if not l.strip().startswith("```")]
    code = "\n".join(lines)
    code = re.sub(r"%([A-Za-z0-9_]+)%", r"WILD_\1", code)
    if "): " in code:
        head, _, tail = code.partition("): ")
        body = tail.replace("; ", "\n    ").replace(";", "\n    ")
        body = re.sub(r"(if [^:]+:)\s*", r"\1\n        ", body)
        code = head + "):\n    " + body
    return code


# --------------------------------------------------------------------------- #
def build(cases, intents, symptoms, retrieve, out_path, sense=None,
          max_cands=200, max_guess=8, max_cand_paths=16,
          oracle=False, split_at=None, progress=True,
          strict=True, legacy=False, allow_missing_intents=0,
          min_distinct=0.5):
    """Run retrieval + alignment over every case and write the cache.

    `retrieve(case, symptom, guessed_names) -> [(key, path, func_name, score)]`
    is injected rather than imported so this can be exercised without a corpus.

    STRICT BY DEFAULT. A wrong number is worse than no number, so a malformed
    dataset, a missing intent, a degenerate corpus of flows or an unparseable
    TARGET raises instead of quietly scoring zero. Corpus noise we do not
    control -- a repository file that does not parse -- is counted against a
    tolerance instead, and the counts are printed either way.
    """
    src = FunctionSource()
    require(cases, "no cases", DataError)
    require(len(symptoms) >= len(cases) or not strict,
            f"{len(symptoms)} symptoms for {len(cases)} cases -- every case "
            f"needs its own report text", DataError)

    # -- CONTRACT CHECKS, BEFORE ANY WORK ------------------------------------
    for i, c in enumerate(cases):
        require(c.get("target_key") and "::" in c["target_key"],
                f"case {i}: target_key missing or malformed ({c.get('target_key')!r})",
                DataError)
        require(c.get("qname"), f"case {i}: no qname", DataError)

    missing = [i for i in range(len(cases)) if i not in intents]
    if missing and strict:
        require(len(missing) <= allow_missing_intents,
                f"{len(missing)} case(s) have no intent: "
                f"{missing[:10]}{'...' if len(missing) > 10 else ''}\n"
                f"  Run regen_intents.py, or pass allow_missing_intents. A "
                f"case with no structural guess\n"
                f"  is scored on lexical evidence alone, which is a different "
                f"experiment -- not a default.", DataError)

    # -- THE CHECK THAT WAS MISSING ------------------------------------------
    flows, guess_cache = {}, {}
    for i, intent in intents.items():
        if "paths" in intent:
            flows[i] = FS.validate_flow(intent, i)
        elif legacy:
            continue
        elif strict:
            raise FlowError(
                f"case {i}: intent has no `paths`. The `flow_pseudo_code` "
                f"format is legacy and is\n  the one that produced 345 "
                f"identical stubs; regenerate with regen_intents.py, or pass "
                f"legacy=True\n  to score it anyway and know what you are "
                f"looking at.", case=i)
    if flows:
        # `min_distinct` is a parameter, not a constant, because a small or
        # deliberately repetitive dataset is a real thing -- but lowering it is
        # then a decision someone made and can be seen in the call, rather than
        # a check that was never there.
        stats = FS.assert_corpus_sane(flows, min_distinct=min_distinct)
        print(f"  flows: {stats['n']}, {stats['distinct']} distinct structures "
              f"({100 * stats['distinct'] / max(1, stats['n']):.0f}% unique), "
              f"median {stats['median_paths']} path(s)")
    rows_tbl: Dict[tuple, int] = {}        # feature vector -> row id
    rows_list: List[List[int]] = []

    pair_row: List[int] = []               # -> row id in rows_list
    pair_group: List[int] = []             # -> group id
    group_cand: List[int] = []             # group -> candidate id
    cand_case: List[int] = []
    cand_scalars: List[List[float]] = []
    cand_is_target: List[bool] = []
    cand_file: List[int] = []
    cand_key: List[str] = []
    file_ids: Dict[str, int] = {}

    case_pool_raw: List[int] = []
    case_present_raw: List[bool] = []
    case_present_capped: List[bool] = []
    case_pool: List[int] = []
    case_guess_paths: List[int] = []
    case_conf: List[float] = []

    t0 = time.perf_counter()
    for idx, case in enumerate(cases):
        symptom = symptoms[idx] if idx < len(symptoms) else case.get("symptom", "")
        intent = intents.get(idx, {})
        guessed = intent.get("possible_names", []) or []
        if idx in flows:
            guess_paths = FS.flow_to_paths(flows[idx])
        elif legacy and intent.get("flow_pseudo_code"):
            guess_paths = S.paths_of_source(
                _preprocess_llm_code(intent["flow_pseudo_code"]))
        else:
            guess_paths = []

        target_key = case["target_key"]
        cands = retrieve(case, symptom, guessed)
        #: THE SENSE SCALAR, if a projector was supplied. `retrieve` owns the
        #: corpus, so it also owns the space built over it -- `build` never
        #: learns what a repository is.
        sense_of = (sense(case, symptom, guessed,
                          [o.get("kind") for p in (intent.get("paths") or ())
                           for o in (p.get("ops") or ())])
                    if sense else None)

        present_raw = any(k == target_key for k, _p, _n, _s in cands)
        #: THE POOL BEFORE THE CUT, WHICH IS A DIFFERENT FACT FROM THE POOL
        #: AFTER IT. `case_pool` is recorded after `max_cands`, so it can never
        #: exceed it and cannot tell you whether retrieval itself was capped.
        #: Without this, a case that lost a scoring race against 900 candidates
        #: and a case the seam never reached at all look identical afterwards --
        #: and they need opposite fixes.
        pool_raw = len(cands)
        cands.sort(key=lambda r: -r[3])
        if len(cands) > max_cands:
            cands = cands[:max_cands]
        present_capped = any(k == target_key for k, _p, _n, _s in cands)

        if oracle and not present_capped:
            # Explicit, and it changes what every number downstream means.
            cands.append((target_key, case.get("target_path", ""),
                          case.get("qname", ""), 0.0))
            present_capped = True

        case_present_raw.append(present_raw)
        case_present_capped.append(present_capped)
        case_pool.append(len(cands))
        case_pool_raw.append(pool_raw)
        case_guess_paths.append(len(guess_paths))
        # THE CONFIDENCE GATE'S INPUT. Absent means 0.5, and that default is
        # itself a finding: every entry of the 20-case batch omitted the field,
        # so the "dynamic confidence" formula ran at a constant 0.5 for all of
        # them without anything saying so.
        case_conf.append(float(intent.get("name_confidence", 0.5)))

        max_lex = max([s for _k, _p, _n, s in cands] or [1.0]) or 1.0
        for key, path, fname, lex in cands:
            cid = len(cand_case)
            cand_case.append(idx)
            cand_key.append(key)
            cand_is_target.append(key == target_key)
            rel = key.split("::")[0]
            cand_file.append(file_ids.setdefault(rel, len(file_ids)))

            cpaths = src.of(path, fname) if path else []
            if key == target_key and strict and not cpaths:
                raise DataError(
                    f"case {idx}: retrieval returned the TARGET "
                    f"{target_key!r} but its source could not be read or "
                    f"parsed at {path!r}.\n  Scoring it would compare the "
                    f"right answer against nothing and record a miss that is "
                    f"not the ranker's.")
            ratio = (len(cpaths) / len(guess_paths)) if guess_paths else 0.0
            cand_scalars.append([lex / max_lex,
                                 name_similarity(guessed, fname),
                                 min(ratio, 4.0),
                                 sense_of(key) if sense_of else 0.0])

            prows, gids = A.align_all(guess_paths, cpaths,
                                      max_guess, max_cand_paths)
            base = len(group_cand)
            seen: Dict[int, int] = {}
            for row, gi in zip(prows, gids):
                key_t = tuple(row)
                rid = rows_tbl.get(key_t)
                if rid is None:
                    rid = len(rows_list)
                    rows_tbl[key_t] = rid
                    rows_list.append(row)
                g = seen.get(gi)
                if g is None:
                    g = base + len(seen)
                    seen[gi] = g
                    group_cand.append(cid)
                pair_row.append(rid)
                pair_group.append(g)

        if progress and (idx % 10 == 0 or idx == len(cases) - 1):
            el = time.perf_counter() - t0
            eta = el / (idx + 1) * (len(cases) - idx - 1)
            print(f"  [{idx + 1}/{len(cases)}] pool {len(cands):4d}  "
                  f"pairs {len(pair_row):,}  rows {len(rows_list):,}  "
                  f"elapsed {_hms(el)} eta {_hms(eta)}", flush=True)

    n = len(cases)
    if split_at is None:
        split_at = int(n * 0.85)
    case_split = np.zeros(n, dtype=np.int8)
    case_split[split_at:] = 1

    np.savez_compressed(
        out_path,
        version=np.int32(CACHE_VERSION),
        feature_names=np.array(A.FEATURE_NAMES + A.SCALAR_NAMES, dtype=object),
        rows=np.array(rows_list, dtype=np.int16).reshape(-1, A.N_FEATURES),
        pair_row=np.array(pair_row, dtype=np.int32),
        pair_group=np.array(pair_group, dtype=np.int32),
        group_cand=np.array(group_cand, dtype=np.int32),
        cand_case=np.array(cand_case, dtype=np.int32),
        cand_scalars=np.array(cand_scalars, dtype=np.float32).reshape(
            -1, A.N_SCALARS),
        cand_is_target=np.array(cand_is_target, dtype=bool),
        cand_file=np.array(cand_file, dtype=np.int32),
        cand_key=np.array(cand_key, dtype=object),
        case_present_raw=np.array(case_present_raw, dtype=bool),
        case_present_capped=np.array(case_present_capped, dtype=bool),
        case_pool=np.array(case_pool, dtype=np.int32),
        case_pool_raw=np.array(case_pool_raw, dtype=np.int32),
        case_guess_paths=np.array(case_guess_paths, dtype=np.int32),
        case_conf=np.array(case_conf, dtype=np.float32),
        case_split=case_split,
        oracle=np.bool_(oracle),
    )

    size = os.path.getsize(out_path) if os.path.isfile(out_path) else 0
    print(f"\n  wrote {out_path}  ({size / 1e6:.1f} MB)")
    print(f"  {n} cases, {len(cand_case):,} candidates, "
          f"{len(pair_row):,} pairs, {len(rows_list):,} distinct rows "
          f"({100 * len(rows_list) / max(1, len(pair_row)):.1f}% unique)")
    print(f"  RETRIEVAL PRESENT (raw)     {sum(case_present_raw)}/{n}")
    print(f"  RETRIEVAL PRESENT (capped)  {sum(case_present_capped)}/{n}"
          + ("   <-- the top-%d cut is losing answers" % max_cands
             if sum(case_present_capped) < sum(case_present_raw) else ""))
    if oracle:
        print("  ORACLE INJECTION IS ON. Hit@k below is 'given the answer is "
              "in the pool',\n  not end-to-end localisation. Do not compare "
              "it to a run without it.")
    print(f"  files parsed {src.parsed:,}")
    print(src.unparsed.line())
    print(src.missing_fn.line())
    print(src.class_scope.line())
    if strict:
        src.unparsed.check()
        src.missing_fn.check()
    return out_path


# --------------------------------------------------------------------------- #
def default_retriever(root_of, max_funcs=900, hop=0.5,
                      terms_of=None, dirs_of=None, prefer_of=None,
                      prefer_w=3.0):
    """The real lexical stage.

    There is now ONE web_locator: `Aeve_web/web_locator.py` rebinds itself to
    `thinking.web_locator` in `sys.modules`, so both import paths are the same
    module object and cannot drift. The path is still printed -- it is the
    cheapest possible proof of which file actually ran.
    """
    import asyncio
    try:
        from thinking.web_locator import candidate_functions
        import thinking.web_locator as _wl
    except Exception:                                         # noqa: BLE001
        from web_locator import candidate_functions           # type: ignore
        import web_locator as _wl                             # type: ignore
    print(f"  retrieval: {getattr(_wl, '__file__', '?')}")

    #: PHASE 1 IS NOT A SEPARATE STEP, AND IT IS NOT ONE STAGE EITHER.
    #:
    #: It runs here, lazily, inside `candidate_functions`, and it is the same
    #: chain `c2e_web.py --select` runs in run_func.bat:
    #:
    #:    1  PROJECT DICTIONARY   Web().build over every file -- vocab, whole,
    #:                            part, postings, swapctx. Cached on the CONTENT
    #:                            signature of the corpus, so injecting the 20
    #:                            bugs invalidated it and this run rebuilds.
    #:    2  ENGLISH SPLIT        english_words(symptom) -- no dictionary, plain
    #:                            split, because anything cleverer decides what
    #:                            reaches the dictionary before the dictionary
    #:                            gets a say.
    #:    3  SCOPE                web.scope_of -- which component the complaint
    #:                            names. Scope comes from the RAW symptom only.
    #:    4  THE SWAP (the seam)  web.land_english -- english -> WordNet and
    #:                            morphology bridge -> kept only if THIS repo
    #:                            (and, when scoped, this component) speaks it
    #:                            -> the identifiers the repo actually builds
    #:                            from those words.
    #:    5  GENERATION           web.compose(run=8) -- the real lines carrying
    #:                            the most of those tokens, ranked also by how
    #:                            far each disagrees with its own codebase.
    #:    6  COLLAPSE             lines -> enclosing function, which is what the
    #:                            ranking stack below actually consumes.
    #:
    #: Stage 4's bridge runs regardless. What `expand` switches is the OTHER
    #: expander -- `_expand_terms` over model-supplied `extra_terms` -- and it
    #: is OFF by default here on purpose: run_func.bat step 6 exists precisely
    #: because that layer was wired in on an argument, never a measurement.
    #: Turning it on changes what lands, never what is in scope.
    scaled = {}

    def _scale(root):
        if root in scaled:
            return
        scaled[root] = True
        t0 = time.perf_counter()
        web = _wl._web(root)
        dt = time.perf_counter() - t0
        nf = len(web.files)
        try:
            fns = sum(len({v for v in web.func_of(fi).values() if v})
                      for fi in range(nf))
            lines = sum(len(web.func_of(fi)) for fi in range(nf))
        except Exception:                                     # noqa: BLE001
            fns = lines = -1
        vocab = len(getattr(web, "vocab", ()) or ())
        whole = len(getattr(web, "whole", ()) or ())
        print(f"\n  --- PHASE 1: dictionary for {root} ---")
        print(f"    {nf:,} files, {lines:,} code lines, {fns:,} functions")
        print(f"    {vocab:,} dictionary tokens, {whole:,} whole identifiers"
              f"   (built/loaded in {dt:.1f}s)")
        print(f"    per case below: terms -> scope -> landed -> lines -> pool"
              f"   (that is stages 2-6)\n", flush=True)

    def retrieve(case, symptom, guessed):
        root = root_of(case)
        _scale(root)
        #: THE GUESSED NAMES GO IN AS `extra_terms`, NOT INTO THE SYMPTOM.
        #:
        #: They were being concatenated onto the symptom string, and that
        #: string is what `scope_of` reads -- so the model's guessed function
        #: names were choosing the COMPONENT. Measured on the 20 L2D cases,
        #: six of the thirteen misses were scoped by a word that exists only
        #: in the guess list (`check`, `init`, `fix`, `block`); the raw
        #: symptom named nothing at all in those cases, which is the correct
        #: answer and would have searched the whole corpus.
        #:
        #: web_locator's own contract already says it: the expansion widens
        #: what LANDS, never what is in scope. Passing them through
        #: `extra_terms` is that contract, and it needs `expand=True` because
        #: that is the switch that filters them against the repo vocabulary.
        #:
        #: PHASE 1 TAKES THREE THINGS FROM THE FAST MODEL, NOT ONE. The flow
        #: gives the structure and `possible_names`; `--terms` gives the query
        #: expansion; `--dirs` gives the directory judgement that decides
        #: scope. Only the first was ever wired up here, which left `scope_of`
        #: guessing the component from whichever English word happened to sit
        #: in a path.
        extra = list(guessed or ())
        case_dirs = (list(dirs_of(case) or ()) if dirs_of else None)
        if terms_of is not None:
            extra += list(terms_of(case) or ())
        funcs, named, n_scope, t = asyncio.run(asyncio.to_thread(
            candidate_functions, root, symptom, hop=hop, max_funcs=max_funcs,
            extra_terms=extra, expand=True,
            dirs=case_dirs,
            #: A CHOOSER THAT NAMED NOTHING IS NOT THE SAME AS NO CHOOSER.
            #: With a --dirs-file supplied, an empty list means "it looked and
            #: could not tell", and the answer to that is the whole corpus.
            #: Leaving `scope_of` in charge there reinstates exactly the
            #: guess the directory channel was built to replace.
            scope_fallback=(dirs_of is None),
            prefer=(list(prefer_of(case) or ()) if prefer_of else None),
            prefer_w=prefer_w))
        #: THE FUNNEL, PER CASE. `lines` is what generation produced; `pool` is
        #: what survived the collapse to functions and the cap. A case that goes
        #: wrong here cannot be rescued by any weight downstream, so the numbers
        #: that decide that are printed where the failure happens.
        np_ = t.get("prefer_files") or 0
        boost = f" | x{prefer_w:g} on {np_} file(s)" if np_ else ""
        print(f"      terms {t.get('terms', 0):3d}"
              f"{' OVERRULED scope_of' if t.get('scope_overruled') else ''}"
              f"{' no dirs -> WHOLE REPO' if t.get('scope_dropped') else ''}"
              f"{boost}"
              f"{'' if t.get('expand_ok') else ' (expander UNAVAILABLE)'}"
              f" | scope {n_scope:5,} files"
              f" | lines {t.get('candidate_lines', 0):6,}"
              f" | pool {len(funcs):4,} fn"
              f" | {t.get('generate_lines', 0.0):5.1f}s gen", flush=True)
        return [(k, e["path"], e["name"].split(".")[-1], float(e.get("score", 0.0)))
                for k, e in funcs.items()]
    return retrieve


def default_sense(root_of, verbose=True):
    """(case, symptom, guessed, flow_ops) -> (candidate key -> similarity).

    One space per corpus, built the first time that corpus is touched and
    reused for every case on it -- the same lazy-per-root shape as the
    retriever, for the same reason: the build is the expensive part and it is
    a property of the repository, not of the report.
    """
    import sense as SN
    try:
        import thinking.web_locator as _wl
    except Exception:                                          # noqa: BLE001
        import web_locator as _wl                              # type: ignore
    spaces = {}

    def project(case, symptom, guessed, flow_ops):
        root = root_of(case)
        sp = spaces.get(root)
        if sp is None:
            web = _wl._web(root)
            sp = SN.SenseSpace(web, root, verbose=verbose).build()
            spaces[root] = sp
        import c2e_web as W
        words = W.english_words(symptom)
        #: THE LANDED SET IS THE POINT. It is the report already expanded
        #: through the project dictionary, carrying its landing weights, so
        #: both sides have been through the same corpus before they meet.
        try:
            landed = sp.web.land_english(words, only=None, hop=0.5)
        except Exception:                                      # noqa: BLE001
            landed = None
        q = sp.query(words, landed=landed, flow_ops=flow_ops or (),
                     extra=guessed or ())
        return lambda key: sp.similarity(q, key)

    return project


def load_dataset(cases_path, symptoms_path, intents_path, root_prefix=""):
    cases = json.load(open(cases_path, encoding="utf-8"))
    cases = cases.get("cases", cases) if isinstance(cases, dict) else cases
    syms = json.load(open(symptoms_path, encoding="utf-8")) if symptoms_path else []
    symptoms = [s.get("symptom", "") if isinstance(s, dict) else str(s)
                for s in syms]
    intents: Dict[int, dict] = {}
    if intents_path:
        for f in json.load(open(intents_path, encoding="utf-8")):
            intents[int(f.get("id", -1))] = f
    for c in cases:
        rel = (c.get("file") or "").replace("\\", "/")
        if root_prefix and rel.startswith(root_prefix):
            rel = rel[len(root_prefix):].lstrip("/")
        c["target_rel"] = rel
        c["target_key"] = f"{rel}::{c.get('qname', '')}"
    return cases, symptoms, intents


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--cases", required=True)
    ap.add_argument("--symptoms", default="")
    ap.add_argument("--intents", default="")
    ap.add_argument("--root", required=True,
                    help="corpus root; use --root-key to pick per case")
    ap.add_argument("--root-key", default="",
                    help="case field naming the project, with --root-map")
    ap.add_argument("--root-map", default="",
                    help="JSON {project: root} when a dataset spans repos")
    ap.add_argument("--root-prefix", default="",
                    help="strip this from case['file'] to get the repo-relative path")
    ap.add_argument("--out", default="features.npz")
    ap.add_argument("--max-cands", type=int, default=200)
    ap.add_argument("--max-guess-paths", type=int, default=8)
    ap.add_argument("--max-cand-paths", type=int, default=16)
    ap.add_argument("--split-at", type=int, default=None,
                    help="first TEST case index (default: 85%% train)")
    ap.add_argument("--legacy-intents", action="store_true", dest="legacy",
                    help="accept the old `flow_pseudo_code` field. Off by "
                         "default: that format produced 345 identical stubs "
                         "and nothing noticed.")
    ap.add_argument("--allow-missing-intents", type=int, default=0,
                    help="tolerate this many cases with no structural guess. "
                         "They are scored on lexical evidence alone, which is "
                         "a different experiment.")
    ap.add_argument("--min-distinct", type=float, default=0.5,
                    help="fraction of flows that must be structurally "
                         "distinct. Lower it only for a knowingly repetitive "
                         "dataset.")
    ap.add_argument("--no-strict", action="store_true", dest="no_strict",
                    help="do not raise on contract violations. There is no "
                         "good reason to pass this on a real run.")
    ap.add_argument("--terms", default="",
                    help="{case id: [extra query terms]} from the fast model. "
                         "Filtered against the repo vocabulary before use; "
                         "widens what LANDS, never what is in scope.")
    ap.add_argument("--no-sense", action="store_true", dest="no_sense",
                    help="build without the sense_sim scalar (it is written "
                         "as 0.0). The ablation row: everything else "
                         "unchanged, so the two caches are comparable.")
    ap.add_argument("--prefer-w", type=float, default=3.0,
                    help="score multiplier for a file named in the `prefer` "
                         "list. A boost, never a gate: a wrong entry costs "
                         "rank and can never cost presence.")
    ap.add_argument("--dirs-file", default="", dest="dirs_file",
                    help="{case id: {\"dirs\": [...]}} from the fast model, "
                         "chosen from the DIRECTORY LISTING alone. This is "
                         "what decides scope; without it `scope_of` guesses "
                         "the component from one word of the complaint.")
    ap.add_argument("--oracle", action="store_true",
                    help="inject the target when retrieval missed it. Off by "
                         "default because it makes Hit@k mean something else.")
    a = ap.parse_args()

    cases, symptoms, intents = load_dataset(
        a.cases, a.symptoms, a.intents, a.root_prefix)
    rmap = json.load(open(a.root_map, encoding="utf-8")) if a.root_map else {}

    def root_of(case):
        if a.root_key and rmap:
            return rmap.get(case.get(a.root_key), a.root)
        return a.root

    print(f"  {len(cases)} cases")
    def _keyed(path):
        """Accept a case id, a qname or a file path as the key -- `dir_pick`
        writes qnames, a per-case generator writes ids, and a run that mixes
        the two must not silently return nothing for half the cases."""
        if not path:
            return None
        raw = json.load(open(path, encoding="utf-8"))

        def of(case):
            for k in (str(case.get("_id", "")), case.get("qname"),
                      case.get("file"), (case.get("file") or "").replace("\\", "/")):
                if k and k in raw:
                    v = raw[k]
                    return v.get("dirs", v) if isinstance(v, dict) else v
            return []
        return of

    for n, c in enumerate(cases):
        c["_id"] = n
    terms_of = _keyed(a.terms)
    dirs_of = _keyed(a.dirs_file)
    prefer_raw = (json.load(open(a.dirs_file, encoding="utf-8"))
                  if a.dirs_file else {})

    def prefer_of(case):
        for k in (str(case.get("_id", "")), case.get("qname"),
                  case.get("file")):
            v = prefer_raw.get(k) if k else None
            if isinstance(v, dict):
                return v.get("prefer") or []
        return []
    if a.dirs_file:
        n_empty = sum(1 for c in cases if not (dirs_of(c) or ()))
        print(f"  dirs: {len(cases) - n_empty}/{len(cases)} cases gated by the "
              f"model's directory pick"
              + (f"; {n_empty} ungated (whole corpus)" if n_empty else ""))
    retrieve = default_retriever(root_of, terms_of=terms_of, dirs_of=dirs_of,
                                 prefer_of=prefer_of, prefer_w=a.prefer_w)
    build(cases, intents, symptoms, retrieve, a.out,
          sense=(None if a.no_sense else default_sense(root_of)),
          max_cands=a.max_cands, max_guess=a.max_guess_paths,
          max_cand_paths=a.max_cand_paths, oracle=a.oracle,
          split_at=a.split_at, strict=not a.no_strict, legacy=a.legacy,
          allow_missing_intents=a.allow_missing_intents,
          min_distinct=a.min_distinct)
    return 0


if __name__ == "__main__":
    from errors import RankError
    try:
        sys.exit(main())
    except RankError as ex:
        # A contract violation is not a traceback to skim -- it is the answer.
        print(f"\nREFUSED: {ex}", file=sys.stderr)
        sys.exit(2)
