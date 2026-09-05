"""
c2e_eval — recall@k for the English-logic localizer, over known planted bugs.

WHY THIS EXISTS
    Every knob in code2english.py (chunk size, model, header contents, HyDE
    wording, gate cap, fusion) trades recall against cost, and none of them can
    be judged by looking at a top-15. The first run here "found nothing"; the
    second put the real bug at fused #1 -- same corpus, same model, only the
    query text changed. Without a number, that difference is invisible.

    It also protects against the failure that already happened once: `--find
    shuffle` matched a TEST MOCK and reported rank #1 for the wrong function.
    Ground truth here is (file, qname), never a bare name.

CASES FILE (JSON list)
    [
      {"symptom": "The shuffle button ... acts like repeat is on instead.",
       "queries": ["a function shuffle taking self: ... state dot get ...",
                   "an async function set shuffle ..."],
       "file": "components/volumio/media_player.py",
       "qname": "Volumio.shuffle",
       "anchors": ["shuffle", "media_player"]}
    ]

USAGE
    python c2e_eval.py D:\\ha_core cases.json --model all-MiniLM-L6-v2
    python c2e_eval.py D:\\ha_core cases.json --model onnx/D:\\Aeve\\models\\minilm-int8
    python c2e_eval.py D:\\ha_core cases.json --no-gate      # what the gate costs
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import code2english as c2e  # noqa: E402

KS = (1, 5, 10, 25, 50, 100)


def _slash(p: str) -> str:
    """One path spelling for comparison. NEVER compare paths on os.sep here:
    the Rust renderer emits "/" and `os.path.relpath` emits "\\" on Windows, so
    an os.sep-normalised needle misses every Rust-rendered unit -- silently, as
    a recall failure rather than an error."""
    return p.replace("\\", "/").lower()


def rank_of(rows, want_file: str, want_name: str):
    """1-based rank of the ground-truth site, or None. Matched on BOTH file and
    name -- a bare name is ambiguous (21 functions in ha_core are `shuffle`)."""
    wf = _slash(want_file)
    for i, row in enumerate(rows, 1):
        u = row[0]
        if wf and wf not in _slash(u.file):
            continue
        if u.qname == want_name or u.qname.endswith("." + want_name):
            return i
    return None


_WALKS: dict = {}


def _walk(root: str, skip_tests: bool):
    """The file list, walked once per (root, skip_tests) instead of per case.

    os.walk over 18,468 files is not free, and nothing about it changes between
    cases in a single run.
    """
    key = (root, skip_tests)
    if key not in _WALKS:
        _WALKS[key] = c2e.walk_python(root, skip_tests=skip_tests)
    return _WALKS[key]


def _shared(args, name: str, make):
    """One long-lived object per run, so the per-instance memoisation inside
    FileGate/FunctionGate survives across cases rather than being thrown away
    with the object that held it."""
    got = getattr(args, "_shared", None)
    if got is None:
        got = args._shared = {}
    if name not in got:
        got[name] = make()
    return got[name]


def _splice(original, refit, n):
    """Put the refitted order at the top, leave everything past `n` alone.

    A refit that can only reorder its own shortlist cannot lose a candidate --
    the tail is carried through untouched, in its original order. That matters
    because pseudo-relevance feedback amplifies whatever is already in the set,
    error included: if the shortlist is homogeneous the refit has nothing to
    discriminate on and can scatter it. Bounding the damage to the first `n`
    is what makes the experiment safe to run.
    """
    seen = {(r[0].file, r[0].qname) for r in refit}
    tail = [r for r in original if (r[0].file, r[0].qname) not in seen]
    return list(refit) + tail


def _refit_top(root, ranked, queries, embed, args, prior, cache, n):
    """Re-fit every corpus statistic ON THE SHORTLIST, then re-rank it.

    WHY THIS IS NOT THE SAME AS SCORING THE TOP N AGAIN.

    Every ranker here is pointwise -- `LexicalIndex.score` sums per-term IDF,
    `rank_vector` max-pools a cosine per unit -- so handing them a subset
    produces identical scores in an identical order. Re-scoring a shortlist is
    provably a no-op and there is no point building it.

    What is NOT pointwise is where the STATISTICS come from:

      * `LexicalIndex.idf` is log(n / |posting|) + 1 over whatever units it is
        given. Fitted on 1,500 mixed functions, `setup` and `async` still look
        mildly informative. Fitted on 100 candidates that are all setup
        functions, any word present in all 100 collapses to 1.0 while a word in
        3 of them rises to ~4.5. The generic vocabulary currently drowning
        `insteon/services.py` -- returns, object, real, result, value -- is
        merely common globally and UNIVERSAL locally, which is a far stronger
        reason to discount it.

      * `_pool_queries` standardises each query's similarity distribution
        across the candidate set. That mean is presently set by ~1,400
        obviously-wrong units, so the genuinely close candidates arrive
        compressed into the top of the z-range with nothing separating them.
        Re-centring on 100 hard cases spreads exactly the band that decides
        recall@1.

    The measured headroom is in that band: A2 is 55% at rank 1 against 80% at
    rank 5, so five cases sit inside the top five and not first.

    THE RISK, stated because it is not small. If the file gate and the plan
    prior already narrowed to one component, the DISCRIMINATING token is in all
    100 too and collapses along with the junk, leaving noise to decide the
    order. This is the standard failure of pseudo-relevance feedback and it is
    why the flag defaults to 0 and why `_splice` bounds the blast radius to the
    first `n`.
    """
    subset = [r[0] for r in ranked[:n]]
    if len(subset) < 3:
        return None
    qtext = " ".join(queries)
    # stage2=0: the cascade is a COST optimisation and the shortlist is already
    # small, so routing it again would only add a chance to drop something.
    v = c2e.rank_two_stage(queries, subset, embed, cache, stage2=0,
                           top_k=len(subset), verbose=False,
                           router_fn=getattr(args, "_router", None),
                           w_head=args.head_weight)
    l = c2e.rank_lexical(qtext, subset, len(subset))
    x = ([] if getattr(args, "no_structural", False)
         else c2e.rank_structural(qtext, subset, len(subset)))
    if prior:
        l = c2e.prior_boost(l, prior, floor=args.prior_floor)
        v = c2e.prior_boost(v, prior, floor=args.prior_floor)
        if x:
            x = c2e.prior_boost(x, prior, floor=args.prior_floor)
    if not args.no_link_boost:
        l = c2e.link_boost(l, subset, alpha=args.link_alpha)
        v = c2e.link_boost(v, subset, alpha=args.link_alpha)
        if x:
            x = c2e.link_boost(x, subset, alpha=args.link_alpha)
    return [l, v] + ([x] if x else [])


def _graph_expand(g, files, root, top=100, cap=None, force=40, verbose=False):
    """Add the graph neighbours of the best-ranked gated files.

    THE FILE GATE HAS NEVER LOOKED AT STRUCTURE. It scores files on their own
    text, so a file no anchor can name is unreachable by it no matter how the
    weighting is tuned. `homeassistant/helpers/http.py` is the proof: the vague
    symptom literally says "my helpers", and `helpers` is not even in the
    anchor list because `select_anchors` drops it as too common. There is no
    lexical route to that file. There is a structural one -- it is imported by
    a large share of the repo, so it is one hop from files the gate did keep.

    This is the same mistake `pin_files` fixed for the plan prior: the
    knowledge existed, one stage too late to be used. `c2e_graph` was being
    consulted at RANKING, downstream of the stage that had already deleted the
    answer.

    Cost is an adjacency lookup per kept file -- no parsing, no I/O, the graph
    is already built and cached. Bounded by `cap`, and purely additive: nothing
    the gate chose is removed, so this can only widen recall, never narrow it.
    """
    if g is None or not files:
        return files, []
    from collections import Counter
    rel = {}
    for f in files:
        r = os.path.relpath(f, root).replace(os.sep, "/") if root else f
        rel[r] = f
    order = list(rel)[:top]

    # RANK NEIGHBOURS BY HOW MANY KEPT FILES POINT AT THEM.
    #
    # The first version walked the kept files in order and added ALL of file
    # one's neighbours, then all of file two's, stopping at `cap`. It hit the
    # 400 cap on 19 of 20 cases, which means it spent the entire budget on the
    # neighbours of the first handful of files and never looked at the rest --
    # and it still missed `homeassistant/helpers/http.py`, the one file this
    # whole mechanism exists to reach.
    #
    # That is backwards. `helpers/http.py` is imported by a large share of the
    # repo, so it is a neighbour of MANY kept files -- which is precisely the
    # evidence that matters and precisely what a first-come walk throws away.
    # A file that many high-ranked candidates all depend on is a far better
    # candidate for a shared cause than one that a single file happens to
    # import.
    #
    # Ties break on the best rank that referenced the neighbour, so among files
    # cited equally often the one cited by a better candidate wins.
    # NEVER ADMIT A CANDIDATE YOU WILL NOT PROTECT.
    #
    # This admitted `cap` (400) files and forced only `force` (40) of them past
    # the function gate. The other ~360 files' units went straight into the
    # competition for the 1500-unit cap and diluted it. Measured, G3 vs H0 --
    # identical except for this flag:
    #
    #   units before the function gate   42,251 -> 47,522
    #   shelly binary_sensor::__init__    rank 3 -> LOST
    #                                     (bm25 2362 of 3960 matched, cap 1500)
    #   helpers/http.py::json               LOST -> LOST   (the file it was FOR)
    #
    # So it destroyed a rank-3 case and did not rescue the one it was built to
    # reach. A file admitted structurally has, by definition, weak lexical
    # evidence -- it will lose the bm25 competition it was just entered into.
    # Admitting it without forcing it is strictly negative: all of the dilution,
    # none of the protection.
    #
    # One budget now. `cap` defaults to `force`, and passing a larger one is
    # capped down rather than honoured.
    cap = force if cap is None else min(cap, force)
    votes: Counter = Counter()
    best_rank: dict = {}
    for i, r in enumerate(order):
        for nb in g.neighbours(r):
            if nb in rel:
                continue
            votes[nb] += 1
            if nb not in best_rank:
                best_rank[nb] = i
    extra = []
    for nb, _v in sorted(votes.items(),
                         key=lambda kv: (-kv[1], best_rank[kv[0]], kv[0])):
        p = os.path.join(root, nb.replace("/", os.sep))
        if not os.path.isfile(p):
            continue
        extra.append(p)
        if len(extra) >= cap:
            break
    # The most-cited handful are FORCED through the function gate as well.
    # Bounded deliberately: forcing is exempt from the cap, so the budget is
    # `force` files, not `cap` files.
    forced_out = list(extra)          # cap == force: everything admitted is forced
    if verbose and extra:
        top_v = votes.most_common(3)
        print(f"      graph expanded the gate by {len(extra)} neighbour "
              f"file(s) of the top {len(order)} "
              f"(most-cited: {', '.join(f'{n.split(chr(47))[-1]}x{v}' for n, v in top_v)});"
              f" all {len(forced_out)} forced through the function gate)")
    return list(files) + extra, forced_out


def _mk_graph(root, args):
    """Build the reference graph once per run, or return None if unavailable.

    Never fatal. A missing or broken optional stage must degrade to the old
    pipeline, not end the run -- the whole point of an ablation flag is that
    both sides of it work.
    """
    try:
        import c2e_graph
    except Exception as e:                                   # noqa: BLE001
        print(f"  c2e_graph unavailable ({e}); --graph-alpha ignored")
        return None
    try:
        files = _walk(root, args.skip_tests)
        db = c2e._cache_path(root, "graph", "words").replace(".npz", ".db")
        t = time.time()
        g = c2e_graph.RefGraph(root, files, cache_db=db)
        print(f"  reference graph: {g.stats()} in {time.time() - t:.1f}s",
              flush=True)
        return g
    except Exception as e:                                   # noqa: BLE001
        print(f"  reference graph failed ({e}); continuing without it")
        return None


def _mk_git(root):
    try:
        import c2e_lexicon
        return c2e_lexicon.GitEvidence(root)
    except Exception as e:                                   # noqa: BLE001
        print(f"  git evidence unavailable ({e}); --git-weight ignored")
        return None


def _mk_lexicon(root, args):
    """Mine the user-word -> identifier web from the repo, once, then cache.

    ARCH #5 — nothing in this pipeline owned the vocabulary gap. Users write
    "binary sensor never shows as enabled"; the code says `_attr_is_on`. Every
    stage did literal token matching, so those queries matched nothing at all
    (five of twenty, explaining themselves as "terms it hit: (none)").

    The previous stopgap was a hand-written Home Assistant ontology, which is a
    measurement fixture, not architecture -- it is worth exactly zero on the
    next repo. This mines the mapping FROM THE REPOSITORY, so it is a procedure
    rather than a table: docstring prose on one side, identifiers and path
    words on the other, scored by damped NPMI.

    The build is a full repo parse and costs ~90-120s on ha_core. It happens
    once and lands in SQLite; every later run is a cache hit. That is why this
    takes `root` and not the gated `units` -- mining only what one query
    happened to select would learn a vocabulary shaped by the query, which is
    the same collusion the eval was already guilty of.
    """
    try:
        import c2e_lexicon
    except Exception as e:                                   # noqa: BLE001
        print(f"  c2e_lexicon unavailable ({e}); --expand ignored")
        return None
    try:
        db = c2e._cache_path(root, "lexicon", "words").replace(".npz", ".db")
        lx = c2e_lexicon.Lexicon(db)
        if not lx.stats().get("pairs"):
            print("  lexicon: cold — parsing the whole repo once (~2 min), "
                  "then cached", flush=True)
            allu, _ = c2e.build_index(root, verbose=False)
            recs = [{"file": u.file, "qname": u.qname,
                     "doc": (u.english or "")[:2000],
                     "idents": c2e.split_identifier(u.qname).split()}
                    for u in allu]
            t = time.time()
            n = lx.build(recs, verbose=False)
            print(f"  lexicon: {n} pair(s) mined from {len(recs)} unit(s) in "
                  f"{time.time() - t:.1f}s", flush=True)
        return lx
    except Exception as e:                                   # noqa: BLE001
        print(f"  lexicon failed ({e}); continuing without it")
        return None


def run_case(root: str, case: dict, embed, args) -> dict:
    # SAME BUG, DIFFERENT REPORTER. One phrasing is a bet on how articulate the
    # user is; `--style` runs the same 20 bugs as a maintainer, a normal user,
    # or someone terse, so the result is a curve rather than a point.
    symptom = (case.get("symptoms", {}).get(args.style)
               or case.get("symptom", ""))
    # THE RANKERS SEE THE SYMPTOM AND NOTHING ELSE.
    #
    # A case file's `queries` field is IGNORED, deliberately and permanently.
    # plant_bugs used to build it by interpolating the target's own function
    # name into code-shaped templates, and this function fed the result to the
    # vector and lexical rankers in every --style. 20 of 20 cases handed over
    # the answer, while the leak banner -- which only inspected the symptom --
    # reported the run as blind.
    #
    # Reading the field and warning, rather than trusting that no case file
    # contains it, is the point: old case files on disk still have it, and a
    # flag that must be remembered is a leak waiting for the run where someone
    # forgets. There is no flag. The field cannot be used.
    if case.get("queries") or case.get("query"):
        run_case._ignored_q = getattr(run_case, "_ignored_q", 0) + 1
    queries = [symptom] if symptom else []
    # REAL HyDE, when supplied: a hypothesis INVENTED FROM THE SYMPTOM, name
    # and body both, by something that never saw the answer. Keyed by a hash of
    # the symptom, so the generator cannot have looked the target up -- the
    # same audit `--plans` uses. `rank_vector` max-pools over hypotheses, so a
    # wrong guess cannot drag a right one down, which is why several are cheap.
    if getattr(args, "_hyde", None):
        _h = args._hyde.get(_pk) or []
        if _h:
            queries.extend(str(x) for x in _h if x)
            run_case._hyded = getattr(run_case, "_hyded", 0) + 1
    # THE SYMPTOM IS A QUERY, NOT JUST GATE FUEL.
    #
    # It used to be dropped the moment `queries` existed, so both rankers saw
    # only the code-shaped hypotheses -- and those describe a SHAPE that
    # hundreds of Home Assistant functions share exactly ("an async function
    # async setup entry taking self: return TRUE"). The one token that says
    # WHICH of them is meant -- the component name, `insteon`, `esphome`,
    # `season` -- lives in the symptom and reached the gate only. The rankers
    # were being asked to choose between 1,500 near-identical boilerplate
    # functions with the distinguishing word withheld.
    #
    # It belongs here on the merits, not as a trick: the symptom is what a real
    # user actually types, and the rendered header carries the repo path, so
    # "my insteon" has something real to match. `rank_vector` max-pools over
    # hypotheses, so adding one cannot pull a better hypothesis down.


    # THE LLM PLAN, resolved here and not later: developer vocabulary has to be
    # in `queries` BEFORE the vector ranker runs, or the one stage that would
    # benefit most never sees it. Produced offline via `query_plan_prompt` /
    # `parse_query_plan` so the model is swappable and the gain is measurable.
    # Looked up by a HASH OF THE SYMPTOM first. That is what lets the planner
    # be audited: it never receives `file` or `qname`, so it cannot have keyed
    # its answer to the thing it is supposed to be predicting.
    import hashlib as _h
    _pk = _h.sha1(symptom.strip().encode("utf-8")).hexdigest()[:12]
    _plan = (args._plans or {}).get(_pk) \
        or (args._plans or {}).get(case["qname"]) \
        or (args._plans or {}).get(f"{case['file']}::{case['qname']}") or {}
    # ARCH #2 — say out loud when the question contains its own answer.
    _leak = (case.get("leaks") or {}).get(args.style) or []
    if _leak:
        run_case._leaked = getattr(run_case, "_leaked", 0) + 1
    _terms = [str(t) for t in (_plan.get("terms") or []) if t]
    if _terms:
        # As its OWN hypothesis, not appended to the symptom: `_pool_queries`
        # standardises per query, so a term list that matches everything
        # contributes no discrimination instead of drowning the symptom.
        queries.append(" ".join(_terms))
    t0 = time.time()

    files = None
    gate_kept = None
    # Defined before the gate block: --no-gate skips that block entirely, and
    # the auto prior below still wants the anchors. Falls back to the raw
    # anchors, which need no gate — `select_anchors` only refines them by
    # document frequency, and there is no index to ask when the gate is off.
    anchors = c2e.anchors_from(symptom, case.get("anchors"))
    # Files admitted by a NON-LEXICAL route (a plan prior, the graph). They
    # match the symptom's words no better than they ever did -- that is why
    # they needed admitting -- so the function gate has to be told, or it
    # deletes them again one stage later.
    forced: set = set()
    if not args.no_gate:
        print("  gating...", flush=True)
        # ONE gate for the whole run. Building it per case re-opened the
        # database, re-walked 18,468 paths and re-stat'd every one of them --
        # 20 times over, to produce the same index each time. `sync` is still
        # called per case so a mid-run edit is picked up; it now finds nothing
        # to do after the first.
        gate = _shared(args, "gate", lambda: c2e.FileGate(
            c2e._cache_path(root, "gate", "words").replace(".npz", ".db")))
        gate.sync(_walk(root, args.skip_tests), verbose=False)
        anchors = gate.select_anchors(anchors, verbose=False)
        files = gate.candidates_ranked(anchors, cap=args.max_files,
                                       verbose=False,
                                       reserve_frac=args.reserve_frac,
                                       path_weight=args.path_weight)
        # ADMIT FLOOR, stage one. A prior that only re-weights is worthless to
        # a file the gate already deleted, and two of seven losses in the last
        # realistic-phrasing run were exactly that. --no-pin restores the old
        # behaviour so the floor is measurable rather than assumed.
        if not args.no_pin and (_plan.get("prior") or case.get("prior")):
            _before = set(files)
            files = c2e.pin_files(
                files, _plan.get("prior") or case.get("prior") or {},
                _walk(root, args.skip_tests), root=root,
                min_w=args.pin_min, cap=args.pin_cap, verbose=args.explain)
            forced |= {f for f in files if f not in _before}
        # STRUCTURAL EXPANSION. After the lexical gate and the plan prior,
        # add what the graph says is adjacent. Ordered last on purpose: it
        # expands around the best files the two lexical routes found.
        if args.graph_gate:
            _g = _shared(args, "graph", lambda: _mk_graph(root, args))
            files, _gf = _graph_expand(_g, files, root, top=args.graph_gate,
                                       cap=args.graph_gate_cap or None,
                                       force=args.graph_force,
                                       verbose=args.explain)
            forced |= set(_gf)
        gate_kept = len(files)

    # STAGE ATTRIBUTION. "GATE DROPPED IT" names no stage, so diagnosing a miss
    # meant re-running the whole eval per hypothesis -- twice, here. Each stage
    # now records whether the ground truth was still present when it finished,
    # so a miss points at exactly one of them.
    want_f, want_q = case["file"], case["qname"]
    in_files = None
    if files is not None:
        wf = _slash(want_f)
        in_files = any(wf in _slash(f) for f in files)

    if files is not None and (args.explain or in_files is False):
        # Why the FILE gate dropped it -- the one stage --explain could not
        # reach, because it exits before the keyword index is consulted.
        gate = args._shared["gate"]
        total = max(1, gate.stats()[1])
        df = [(t, gate.doc_freq(t)) for t in anchors]
        print(f"      EXPLAIN file gate: kept {len(files)} of {total}")
        print("        anchors used     : " + (", ".join(
            f"{t} ({100 * d / total:.1f}%)" for t, d in df) or "(none)"))
        hit = [t for t, _ in df
               if any(_slash(want_f) in _slash(p) for p in gate._paths_for(t))]
        print(f"        anchors matching the target file : "
              f"{', '.join(hit) or '(NONE — the file gate can never select it)'}")
    print(f"  parsing {len(files) if files is not None else 'all'} file(s)...",
          flush=True)
    units, _ = c2e.build_index(root, only_files=files, verbose=False,
                               include_data=not args.no_data_units)
    n_before = len(units)
    in_units = bool(rank_of([[u] for u in units], want_f, want_q))
    _all_units = units          # kept for --explain after the gate narrows it

    # FUNCTION GATE: eliminate functions sharing no vocabulary with the symptom,
    # even after synonym expansion. Not a ranker -- see FunctionGate.
    if not args.no_func_gate and len(units) > args.func_keep:
        fg = _shared(args, "fgate", lambda: c2e.FunctionGate(
            c2e._cache_path(root, "fgate", "words").replace(".npz", ".db")))
        terms = c2e.expand_terms(symptom, case.get("anchors"),
                                 verbose=True)
        # THE VOCABULARY BRIDGE, applied to the gate's terms specifically,
        # because the gate is where the absence of one was fatal. Expansion
        # only fires for words the repo does NOT already speak -- `Lexicon`
        # enforces that internally, and it is the rule that stops "it's
        # showing on" from becoming a query for the identifier `is_on`.
        if args.expand:
            lx = _shared(args, "lexicon", lambda: _mk_lexicon(root, args))
            if lx is not None:
                got = lx.expand(set(terms), max_terms=8)
                if got:
                    print("      lexicon expanded -> " + ", ".join(
                        f"{w}({sc:.2f})" for w, sc in got))
                    terms = list(dict.fromkeys(list(terms)
                                               + [w for w, _ in got]))
        # Repo-wide index via the Rust extractor when it is built; otherwise
        # index just these units in Python. The fallback is narrower -- it can
        # only filter what the file gate already chose -- so it is a fallback,
        # not an equal path.
        if getattr(args, "repo_index", False):
            if not getattr(run_case, "_indexed", False):
                if fg.index_repo(root) < 0:
                    print("      c2e_extract not built; Python fallback",
                          flush=True)
                run_case._indexed = True
            # Rust is primary; Python only fills what its parser-free heuristic
            # missed in THIS slice, instead of re-doing all 122k functions.
            fg.index_missing(units)
            units = fg.survivors_by_name(
                units, terms, cap=args.func_keep,
                admit_files=files or [], admit_top=args.admit_top,
                admit_forced=forced)
        else:
            fg.index(units, verbose=False)
            units = fg.survivors(units, terms, cap=args.func_keep)
        # Explain the ground truth's fate in the keyword index whenever it did
        # not survive -- or always, with --explain. This is the report that
        # distinguishes "the index never had it", "it had no matching terms"
        # and "it matched but ranked below the cap", which look identical from
        # the outside and need completely different fixes.
        if args.explain or (in_units and not rank_of([[u] for u in units],
                                                     want_f, want_q)):
            tgt = next((u for u in _all_units
                        if rank_of([[u]], want_f, want_q)), None)
            if tgt is not None:
                e = fg.explain(tgt, terms)
                if not e["indexed"]:
                    print(f"      EXPLAIN {e['uid']}: NOT IN THE KEYWORD INDEX")
                else:
                    print(f"      EXPLAIN {e['uid']}")
                    print(f"        indexed keywords : {' '.join(e['keywords'])}")
                    print(f"        symptom terms    : {' '.join(e['terms'])}")
                    print(f"        terms it hit     : "
                          f"{' '.join(e['hit']) or '(none — cannot match)'}")
                    print(f"        bm25 rank        : "
                          f"{e['rank']} of {e['matched']} matched "
                          f"(cap {args.func_keep})")
    cache = None if args.no_cache else \
        c2e._cache_path(root, "vec", "words").replace(".npz", ".db")
    # verbose=True on purpose. This is the slow stage, and a silent slow stage
    # is indistinguishable from a hang -- which is exactly how it read when the
    # header change invalidated every cached chunk and this re-embedded 10k of
    # them with nothing on screen.
    # Two-stage: cheap summary routing over everything, full windows only on
    # the survivors. stage2=0 turns the cascade off so its recall cost can be
    # measured rather than assumed.
    # THE CEILING MEASUREMENT. Lexical and structural need no model at all, so
    # with both gates off they answer the only question that decides whether
    # 100% at rank 100 is reachable: WHEN NOTHING IS DELETED, DOES THE ANSWER
    # RANK INSIDE 100 OUT OF ~140,000?
    #
    # That configuration is otherwise unrunnable. `--no-gate --no-func-gate`
    # means embedding every function in the repo -- ~170,000 chunks, about 90
    # minutes before the first case reports. Dropping the vector ranker removes
    # the only stage that needs the model, and the remaining two are pure
    # index work over text that was going to be rendered anyway.
    #
    # It is a CEILING, not a score: the real pipeline has a third ranker, so
    # fusion can only do better than this on cases where the vector agrees.
    # If lexical and structural cannot place all 20 inside 100 with nothing
    # deleted, no amount of gate work will get there and the answer to "is
    # 100@100 possible" is no.
    if args.no_vector:
        # EMPTY, not zero-scored. A stub that scores every unit 0.0 still comes
        # back in SOME order, and the table then prints a `vector` recall
        # number for a ranker that did not run -- a fabricated column is worse
        # than a missing one. Empty makes it report `-` and drop out of fusion.
        vec = []
    else:
        vec = c2e.rank_two_stage(queries, units, embed, cache,
                                 stage2=args.stage2, top_k=len(units),
                                 verbose=True,
                                 router_fn=getattr(args, "_router", None),
                                 w_head=args.head_weight)
    print("  ranking...", flush=True)

    qtext = " ".join(queries)
    lex = None
    # THIRD SURFACE. Same corpus, scored on typed structure -- the function's
    # own name, string/number literals, the renderer's loud operator tokens,
    # the repo path, and the shape the hypothesis claims. Aboutness cannot
    # separate 14 `async_setup_entry` in one component; a literal that occurs
    # twice in the repo can. Measured on exactly that shape: a symptom naming
    # the literal moves the answer from rank 10 to rank 1.

    # A module-level description is a SIGNPOST, not a bug site. Carry its score
    # to the code it names, damped by how many things name that code.
    # An LLM given the symptom and the file listing can say which files are
    # likely -- a judgement retrieval cannot make. Supplied per case as
    # {"prior": {"binary_sensor": 0.9, ...}} so it can be priced like anything
    # else rather than assumed to help.
    _prior = dict(_plan.get("prior") or case.get("prior") or {})
    _floor = args.prior_floor
    # A prior the anchors already imply, when no plan supplied one. Merged
    # UNDER the plan, so an explicit plan always wins on a key it names.
    if args.auto_prior and anchors:
        for k, v in c2e.auto_prior(anchors, root,
                                   _walk(root, args.skip_tests),
                                   weight=args.auto_prior).items():
            _prior.setdefault(k, v)
        _floor = args.auto_prior_floor
    lex = c2e.rank_lexical(qtext, units, len(units))
    stx = ([] if getattr(args, "no_structural", False)
           else c2e.rank_structural(qtext, units, len(units)))
    if _prior:
        lex = c2e.prior_boost(lex, _prior, floor=_floor)
        vec = c2e.prior_boost(vec, _prior, floor=_floor)
        if stx:
            stx = c2e.prior_boost(stx, _prior, floor=_floor)
    if not args.no_link_boost:
        lex = c2e.link_boost(lex, units, alpha=args.link_alpha)
        vec = c2e.link_boost(vec, units, alpha=args.link_alpha)
        if stx:
            stx = c2e.link_boost(stx, units, alpha=args.link_alpha)
    # ARCH #4 — the codebase is a graph, not a bag of documents.
    #
    # Every ranker above scores each unit ALONE. A bug's symptom shows up at a
    # boundary and its cause sits two to four hops away along call and import
    # edges, so scoring in isolation can only find bugs whose text happens to
    # resemble their own symptom. `c2e_graph` propagates rank over the edges
    # instead. It is a RANKING signal and must never gate: over-matching costs
    # a few ranks here and costs the answer in a filter.
    if args.graph_alpha > 0:
        g = _shared(args, "graph", lambda: _mk_graph(root, args))
        if g is not None:
            lex = g.boost(lex, alpha=args.graph_alpha, hops=args.graph_hops)
            vec = g.boost(vec, alpha=args.graph_alpha, hops=args.graph_hops)
            if stx:
                stx = g.boost(stx, alpha=args.graph_alpha,
                              hops=args.graph_hops)

    # ARCH #3 — evidence that does not come from the renderer.
    #
    # lexical, structural and vector all read the same rendered English from
    # the same renderer, so they go blind together and fusion averages three
    # copies of one mistake. Git churn and recency are genuinely independent.
    # Committed history only: the harness plants bugs in the WORKING TREE, so
    # anything reading mtimes or `git status` reads the answer key.
    if args.git_weight > 0:
        ge = _shared(args, "git", lambda: _mk_git(root))
        if ge is not None and ge.available():
            lex = ge.boost(lex, weight=args.git_weight)
            vec = ge.boost(vec, weight=args.git_weight)
            if stx:
                stx = ge.boost(stx, weight=args.git_weight)

    parts = [lex] + ([vec] if vec else []) + ([stx] if stx else [])
    # BOTH fusions, every run. Which one is better is a question about this
    # corpus, not a thing to assert -- and running them side by side costs
    # nothing, because the expensive stage (embedding) has already happened.
    fus_rrf = c2e.fuse_rrf(*parts, k=args.rrf_k, top_k=len(units))
    fus_scr = c2e.fuse_scores(*parts, top_k=len(units))
    fus_bst = c2e.fuse_best(*parts, k=args.rrf_k, top_k=len(units))
    # RRF with a small k. k=60 is tuned for fusing MANY systems of similar
    # quality; with two of very different quality it flattens the top so hard
    # that a vector #1 and a lexical #806 lose to two mediocre-but-agreeing
    # ranks. k=1 keeps the additive behaviour (agreement still counts) while
    # letting a confident #1 actually dominate -- the middle ground between
    # rrf60 and best-rank, and free to compute.
    fus_rrf1 = c2e.fuse_rrf(*parts, k=1, top_k=len(units))

    # NESTED VERIFICATION. Refit the statistics on the shortlist the first pass
    # produced, re-rank it, and splice the result back over the head of each
    # fusion. The tail is untouched, so this can reorder but never lose.
    if args.refit_top:
        _rp = _refit_top(root, fus_rrf, queries, embed, args, _prior, cache,
                         args.refit_top)
        if _rp:
            _n = args.refit_top
            fus_rrf = _splice(fus_rrf,
                              c2e.fuse_rrf(*_rp, k=args.rrf_k, top_k=_n), _n)
            fus_scr = _splice(fus_scr, c2e.fuse_scores(*_rp, top_k=_n), _n)
            fus_bst = _splice(fus_bst,
                              c2e.fuse_best(*_rp, k=args.rrf_k, top_k=_n), _n)
            fus_rrf1 = _splice(fus_rrf1,
                               c2e.fuse_rrf(*_rp, k=1, top_k=_n), _n)
    fus = {"score": fus_scr, "best": fus_bst,
           "rrf1": fus_rrf1}.get(args.fusion, fus_rrf)

    f, q = case["file"], case["qname"]
    present = any(rank_of([[u]], f, q) for u in units)
    # Name the stage that lost it. Order matters: the first `False` is the
    # culprit, everything after it is a consequence.
    if in_files is False:
        lost = "FILE GATE"
    elif not in_units:
        lost = "RENDER"          # file kept, but no unit for it -- parse failure
    elif not present:
        lost = "FUNC GATE"
    else:
        lost = None
    return {
        "case": f"{os.path.basename(f)}::{q}",
        "in_corpus": present,
        "in_files": in_files,
        "in_units": in_units,
        "lost_at": lost,
        "gate_kept": gate_kept,
        "n_before_func_gate": n_before,
        "n_units": len(units),
        "lexical": rank_of(lex, f, q),
        "vector": rank_of(vec, f, q),
        "structural": rank_of(stx, f, q) if stx else None,
        "fused": rank_of(fus, f, q),
        "fused_rrf": rank_of(fus_rrf, f, q),
        "fused_score": rank_of(fus_scr, f, q),
        "fused_best": rank_of(fus_bst, f, q),
        "fused_rrf1": rank_of(fus_rrf1, f, q),
        "seconds": round(time.time() - t0, 1),
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("root")
    p.add_argument("cases")
    p.add_argument("--model", default="all-MiniLM-L6-v2")
    p.add_argument("--max-files", type=int, default=400)
    p.add_argument("--skip-tests", action="store_true")
    p.add_argument("--no-func-gate", action="store_true")
    p.add_argument("--func-keep", type=int, default=c2e.FUNC_KEEP)
    p.add_argument("--repo-index", action="store_true",
                   help="index EVERY function in the repo with the Rust "
                        "extractor, so the function gate is not limited to what "
                        "the file gate already picked")
    p.add_argument("--max-seq", type=int, default=192)
    p.add_argument("--router", metavar="MODEL2VEC_ID",
                   help="static stage-1 model (model2vec), e.g. "
                        "minishlab/potion-base-8M")
    p.add_argument("--device", choices=("auto", "cpu", "cuda"), default="auto")
    p.add_argument("--stage2", type=int, default=300,
                   help="how many summary-routed functions get the full-detail "
                        "pass (0 = no cascade, full pass over everything)")
    p.add_argument("--limit", type=int, default=0,
                   help="run only the first N cases (diagnosing a miss does "
                        "not need 20 of them)")
    p.add_argument("--head-weight", type=float, default=0.0,
                   help="score the header (path + class + function name) as its "
                        "own field, weighted this much against the body. 0 = "
                        "old behaviour. The discriminating token is ~3%% of a "
                        "window, so mean pooling averages it away.")
    p.add_argument("--style", default="terse",
                   choices=("terse", "user", "dev", "vague"),
                   help="which reporter's phrasing to use. terse = the original "
                        "(names the function, omits the observable)")
    p.add_argument("--plans",
                   help="JSON {qname: {terms:[...], prior:{...}}} from an LLM "
                        "given query_plan_prompt(). Absent = no plan.")
    p.add_argument("--prior-floor", type=float, default=0.85,
                   help="how much score a file the LLM ruled OUT still keeps. "
                        "0.85 measured as full upside with bounded downside; "
                        "at 0.25 a wrong guess is 20x worse than not asking.")
    p.add_argument("--no-data-units", action="store_true",
                   help="do not index module-level tables (the vocabulary a "
                        "user actually types lives there)")
    p.add_argument("--no-link-boost", action="store_true",
                   help="do not carry a description's score to the code it "
                        "names. Data units WITHOUT this measured worse.")
    p.add_argument("--link-alpha", type=float, default=0.6)
    # --no-hyde and --no-symptom-query are GONE, not defaulted.
    #
    # The first is now the only behaviour: `queries` is ignored outright, so
    # there is nothing to switch. The second removed the symptom from the query
    # set, which was only meaningful while the HYDE hypotheses were also in it
    # -- with them gone it would leave the rankers nothing at all to match.
    p.add_argument("--hyde", metavar="FILE",
                   help="JSON {sha1(symptom)[:12]: [hypothesis, ...]} from "
                        "llm_hyde.py — hypothetical functions INVENTED from "
                        "the symptom. Not the old `queries` field, which was "
                        "the target's own name in a template and is now "
                        "ignored wherever it appears.")
    p.add_argument("--no-vector", action="store_true",
                   help="skip the embedding ranker entirely. The only stage "
                        "that needs a model, so this makes --no-gate "
                        "--no-func-gate runnable in minutes instead of hours "
                        "— the run that measures whether 100%% at rank 100 is "
                        "reachable at all.")
    p.add_argument("--no-structural", action="store_true",
                   help="drop the structural ranker, to price what it adds")
    p.add_argument("--fusion", choices=("rrf1", "best", "score", "rrf"),
                   default="rrf1",
                   help="which fusion fills the `fused` column; BOTH are always "
                        "computed and reported")
    p.add_argument("--rrf-k", type=int, default=60,
                   help="RRF damping. 60 is tuned for many similar-quality "
                        "systems; smaller lets a confident #1 dominate")


    p.add_argument("--explain", action="store_true",
                   help="report the ground truth's keywords, matched terms "
                        "and bm25 rank even when it survives")
    p.add_argument("--admit-top", type=int, default=50,
                   metavar="N",
                   help="function gate keeps EVERY unit from the N best files "
                        "the file gate ranked, matched or not. 0 = the old "
                        "hard filter, which lost 5 of 20 on user phrasing.")
    p.add_argument("--no-pin", action="store_true",
                   help="do not let a high-confidence plan prior admit files "
                        "the file gate dropped")
    p.add_argument("--pin-min", type=float, default=0.9,
                   help="minimum prior weight that admits a file")
    p.add_argument("--pin-cap", type=int, default=200,
                   help="most files a prior may admit")
    p.add_argument("--graph-alpha", type=float, default=0.0,
                   metavar="A",
                   help="propagate rank over the import/call graph (c2e_graph)."
                        " 0 = off. UNMEASURED — default off on purpose.")
    p.add_argument("--graph-hops", type=int, default=2)
    p.add_argument("--expand", action="store_true",
                   help="bridge user vocabulary to identifiers with the mined "
                        "lexicon (c2e_lexicon). UNMEASURED — off by default.")
    p.add_argument("--git-weight", type=float, default=0.0,
                   help="churn/recency evidence, independent of the text. "
                        "0 = off. UNMEASURED — off by default.")
    p.add_argument("--refit-top", type=int, default=0, metavar="N",
                   help="re-FIT the corpus statistics (lexical IDF, vector "
                        "standardisation) on the top N candidates and re-rank "
                        "them. Re-SCORING a shortlist is a no-op; re-fitting "
                        "is not. 0 = off. UNMEASURED — it can scatter a "
                        "homogeneous shortlist as easily as sharpen it.")
    p.add_argument("--auto-prior", type=float, default=0.0, metavar="W",
                   help="derive a file prior from the anchors themselves — an "
                        "anchor matching a directory name boosts that "
                        "directory at RANKING time, with no model and no "
                        "plan. 0 = off. The gate already weights paths; this "
                        "is the same evidence one stage later, where "
                        "`hardware/__init__.py` sat at rank 115.")
    p.add_argument("--auto-prior-floor", type=float, default=0.6,
                   help="prior_boost floor used when --auto-prior supplies the "
                        "prior. Lower than --prior-floor (0.85) on purpose: "
                        "that floor was set because a WRONG plan prior at 0.25 "
                        "measured 20x worse, and an anchor matched against a "
                        "directory that exists is wrong far less often than a "
                        "model's guess. Still unmeasured — this is the knob.")
    p.add_argument("--path-weight", type=float, default=1.0,
                   help="how much extra an anchor is worth when it appears in "
                        "the file's PATH rather than only its body. The file "
                        "gate indexed source text and nothing else, so the "
                        "file an anchor NAMES scored the same as 330 files "
                        "that mention it once. 0 = the old behaviour.")
    p.add_argument("--reserve-frac", type=float, default=0.5,
                   help="reservation budget for specific anchors, as a "
                        "fraction of --max-files. 0 turns the reservation off "
                        "entirely — it is what protects a file matching only "
                        "the one anchor that names the component.")
    p.add_argument("--graph-gate", type=int, default=0, metavar="N",
                   help="expand the file gate with the graph neighbours of its "
                        "top N files. Reaches files NO anchor can name — the "
                        "gate has never looked at structure. 0 = off.")
    p.add_argument("--graph-force", type=int, default=40, metavar="N",
                   help="of the files --graph-gate admits, how many of the "
                        "most-cited also bypass the FUNCTION gate. A file "
                        "admitted by structure matches the symptom's words no "
                        "better than before, so without this it is deleted one "
                        "stage later.")
    p.add_argument("--graph-gate-cap", type=int, default=0, metavar="N",
                   help="most neighbour files --graph-gate may add. 0 = use "
                        "--graph-force, and a larger value is capped down to "
                        "it: admitting a file you will not force past the "
                        "function gate is pure dilution, measured at one "
                        "rank-3 case destroyed.")
    p.add_argument("--no-gate", action="store_true")
    p.add_argument("--no-cache", action="store_true")
    p.add_argument("--out")
    a = p.parse_args()

    cases = json.load(open(a.cases, encoding="utf-8"))
    a._hyde = {}
    if getattr(a, "hyde", None):
        try:
            a._hyde = json.load(open(a.hyde, encoding="utf-8"))
        except Exception as e:                               # noqa: BLE001
            print(f"  hyde unreadable ({e}); running with the symptom alone")
    a._plans = {}
    if a.plans:
        try:
            a._plans = json.load(open(a.plans, encoding="utf-8"))
        except Exception as e:
            print(f"  plans unreadable ({e}); running without them")
    if a.limit:
        cases = cases[:a.limit]
    # DO NOT LOAD THE MODEL AT ALL under --no-vector. Loading it and then not
    # calling it defeats the entire point: the flag exists so the ceiling run
    # is possible on a machine with no model, no GPU and no network, and a
    # download that fails at startup would take the run with it.
    embed = None if a.no_vector else c2e.load_embedder(
        a.model, max_seq=a.max_seq,
        device=None if a.device == "auto" else a.device)
    a._router = None
    if a.router:
        try:
            a._router = c2e.load_static_embedder(a.router)
        except Exception as e:
            print(f"  static router unavailable ({e}); full pass over everything")
    # WHICH CODE RAN. A full 20-case table was read as measuring a change that
    # was not in the file yet -- the ranks were byte-identical to the previous
    # run and only that coincidence gave it away. A content hash costs nothing
    # and makes "did this include the fix?" a fact rather than an inference.
    import hashlib
    _here = os.path.dirname(os.path.abspath(__file__))
    _stamp = hashlib.sha1()
    for _f in ("code2english.py", "c2e_eval.py"):
        try:
            _stamp.update(open(os.path.join(_here, _f), "rb").read())
        except OSError:
            pass
    print(f"code {_stamp.hexdigest()[:10]}   "
          f"queries={'symptom + HyDE' if a._hyde else 'SYMPTOM ONLY'}")
    print(f"model={a.model}  cases={len(cases)}  "
          f"gate={'off' if a.no_gate else a.max_files}\n")

    print(f"function gate: {'OFF' if a.no_func_gate else f'keep <= {a.func_keep}'}"
          f"   |   stage2: {a.stage2 or 'off (full pass)'}\n", flush=True)
    rows = []
    for i, case in enumerate(cases, 1):
        print(f"case {i}/{len(cases)}: {case.get('qname','?')}", flush=True)
        r = run_case(a.root, case, embed, a)
        rows.append(r)
        miss = "" if r["in_corpus"] else f"   << LOST AT {r['lost_at']}"
        print(f"{i:>3}. {r['case'][:44]:<46}"
              f"lex {str(r['lexical'] or '-'):>5}  "
              f"vec {str(r['vector'] or '-'):>5}  "
              f"str {str(r['structural'] or '-'):>5}  "
              f"rrf {str(r['fused_rrf'] or '-'):>5}  "
              f"rrf1 {str(r['fused_rrf1'] or '-'):>5}  "
              f"best {str(r['fused_best'] or '-'):>5}  "
              f"({r['n_before_func_gate']}->{r['n_units']} fns, "
              f"{r['seconds']}s){miss}")

    print(f"\n{'recall@k':<12}" + "".join(f"{('@' + str(k)):>8}" for k in KS))
    for col in ("lexical", "vector", "structural", "fused_rrf", "fused_rrf1",
                "fused_score", "fused_best"):
        line = f"{col:<12}"
        for k in KS:
            hit = sum(1 for r in rows if r[col] and r[col] <= k)
            line += f"{100 * hit / max(1, len(rows)):>7.0f}%"
        print(line)

    # ARCH #2. A recall number produced from symptoms containing their own
    # answer is not a measurement of retrieval, and printing it without this
    # banner is how it steered every decision here for days.
    _qlk = getattr(run_case, "_ignored_q", 0)
    if _qlk:
        print(f"\n  (ignored a `queries` field on {_qlk} of {len(rows)} case(s)"
              f" — an old case file. Those hypotheses were built from the "
              f"target's own function name; the rankers never saw them.)")
    _lk = getattr(run_case, "_leaked", 0)
    if _lk:
        print(f"\n  !! {_lk} of {len(rows)} symptom(s) in style '{a.style}' "
              f"CONTAIN WORDS OF THE TARGET FUNCTION NAME. The numbers above "
              f"are an upper bound on a question that carries its own answer, "
              f"not a measurement of retrieval. Use --style user or vague for "
              f"a number that means something.")
    else:
        print(f"\n  (no symptom in style '{a.style}' contains a word of its "
              f"target function name"
              + ")")

    dropped = [r for r in rows if not r["in_corpus"]]
    if dropped:
        by = {}
        for r in dropped:
            by[r["lost_at"]] = by.get(r["lost_at"], 0) + 1
        where = ", ".join(f"{n} at the {k}" for k, n in sorted(by.items(),
                                                              key=lambda kv: -kv[1]))
        print(f"\n{len(dropped)} case(s) never reached the ranker ({where}). "
              f"No model change can help those — fix the stage named above. "
              f"--explain prints why each one was dropped.")
    if a.out:
        json.dump(rows, open(a.out, "w", encoding="utf-8"), indent=1)
        print(f"\nwrote {a.out}")


if __name__ == "__main__":
    main()
