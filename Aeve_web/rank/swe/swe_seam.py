"""swe_seam -- WHY the seam cases failed, one function at a time.

    python swe_seam.py --dir swe --repos D:/Aeve/swe_repos --out swe/seam.json

`swe_ceiling.py` says 23 cases were lost with the target's file inside the gate
and room to spare in the pool. That is the expensive bucket -- no cap or gate
change touches it -- so this opens each one up and says what actually happened.

It re-runs phase 1 for those cases only (checkout, dictionary, scope, seam,
generation) and then asks four questions about the target function itself:

  S1  NOTHING REAL LANDED IN IT  no IDENTIFIER of the function was landed by
                                the report -- only floor tokens.

                                The floor matters here and it is why a naive
                                check reads wrong. `land_english` always adds
                                every language keyword and operator at 0.1,
                                and when the sentence lands almost nothing it
                                falls back to `scope_vocab` at 0.3 -- sixty
                                mid-frequency identifiers of the component,
                                chosen without reading the report at all. So a
                                function ALWAYS overlaps `landed` on `return`,
                                `=`, `len`, and often on a backoff identifier
                                it never earned.

                                A real bridge scores 1.0 (rule one), 0.9 (the
                                word is in the repo) or 0.7 x similarity
                                (WordNet). Everything at or below 0.3 is the
                                floor. So S1 is "no token of this function was
                                landed above 0.5", which is the honest
                                statement of the seam having failed.

  S2  LANDED, NEVER COMPOSED    tokens of the function ARE in `landed`, but no
                                line of the function came back from `compose`.
                                The words reached it and the line scorer still
                                did not surface it -- a threshold, or a score
                                too low against the rest of the scope.

  S3  COMPOSED, LOST IN COLLAPSE  lines of the function DID come back, and the
                                function still is not in the pool. That is
                                `func_of` disagreeing with the target name --
                                a module-level line, a class body, a nested or
                                decorated definition, a name mismatch.

  S4  NOT IN THE CORPUS         the file is not in `web.files` at all: the
                                walker skipped it (tests are excluded), or it
                                did not parse. Nothing downstream could ever
                                have found it.

For S1 it also prints what the function is MADE of -- its rarest identifiers,
by document frequency -- next to what the report gave the seam. That pair is
the actual specification for the expansion: those are the words something had
to bridge to and did not.

This is the only diagnostic here that re-runs retrieval, so it is minutes, not
seconds. It reads the corpus, never the patch.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import sys
import warnings

#: Repository docstrings full of `\*` and `\s` are not this run's problem.
#: `ast.parse` emits a SyntaxWarning per occurrence and they bury the output.
warnings.filterwarnings("ignore", category=SyntaxWarning)

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
_up = HERE
for _ in range(4):
    if _up not in sys.path:
        sys.path.insert(0, _up)
    _up = os.path.dirname(_up)

import swe_run as R                                            # noqa: E402


def load_present(d, npz, shard_dir):
    """instance_id -> (present_raw, pool) from the merged cache or the shards."""
    out = {}
    if os.path.isfile(npz):
        z = np.load(npz, allow_pickle=True)
        for i, iid in enumerate(z["case_instance"]):
            out[str(iid)] = (bool(z["case_present_raw"][i]),
                             int(z["case_pool"][i]),
                             int(z["case_pool_raw"][i])
                             if "case_pool_raw" in z.files
                             else int(z["case_pool"][i]))
        return out
    for f in sorted(os.listdir(shard_dir)):
        if not f.endswith(".npz") or not os.path.isfile(
                os.path.join(shard_dir, f + ".ids")):
            continue
        p = os.path.join(shard_dir, f)
        z = np.load(p, allow_pickle=True)
        ids = json.load(open(p + ".ids", encoding="utf-8"))
        for i, iid in enumerate(ids):
            out[str(iid)] = (bool(z["case_present_raw"][i]),
                             int(z["case_pool"][i]),
                             int(z["case_pool_raw"][i])
                             if "case_pool_raw" in z.files
                             else int(z["case_pool"][i]))
    return out


def _optional(path, what):
    """Missing inputs are a fact to state, not a traceback.

    These files can be absent because step 3 was re-run and has not finished,
    or because they were deleted before a rebuild. The diagnosis still works
    without them, but it is then NOT the run that produced the shards, so it
    says so instead of quietly analysing a different configuration.
    """
    if os.path.isfile(path):
        return json.load(open(path, encoding="utf-8")), True
    print(f"  WARNING: {os.path.basename(path)} is missing, so {what}.")
    print(f"           This diagnosis is therefore NOT identical to the run "
          f"that wrote the shards.\n")
    return {}, False


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dir", required=True)
    ap.add_argument("--repos", required=True)
    ap.add_argument("--npz", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--ids", default="",
                    help="comma-separated instance_ids to examine instead of "
                         "the automatic seam set")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--hop", type=float, default=0.5)
    ap.add_argument("--max-funcs", type=int, default=3000)
    ap.add_argument("--show", type=int, default=12,
                    help="how many of the function's rarest identifiers to "
                         "print for an S1 case")
    a = ap.parse_args()

    d = a.dir
    cases = json.load(open(os.path.join(d, "cases.json"), encoding="utf-8"))
    dirs, _ok = _optional(os.path.join(d, "dirs.json"),
                          "the re-run uses no directory gate")
    terms, _ok2 = _optional(os.path.join(d, "terms.json"),
                            "the re-run gets no query expansion")
    syms = json.load(open(os.path.join(d, "symptoms.json"), encoding="utf-8"))
    text_of = [s.get("symptom", "") if isinstance(s, dict) else str(s)
               for s in syms]
    present = load_present(d, a.npz or os.path.join(d, "swe.npz"),
                           os.path.join(d, "shards"))

    try:
        import thinking.web_locator as WL
    except Exception:                                          # noqa: BLE001
        import web_locator as WL                               # type: ignore
    import c2e_web as W

    # Which cases to open up: by default the seam bucket -- absent, inside the
    # gate, pool not full.
    want = []
    if a.ids:
        pick = {x.strip() for x in a.ids.split(",") if x.strip()}
        want = [(i, c) for i, c in enumerate(cases) if c["instance_id"] in pick]
    else:
        full = max((v[2] for v in present.values()), default=0)
        for i, c in enumerate(cases):
            st = present.get(c["instance_id"])
            if not st or st[0]:
                continue                                   # missing, or found
            gate = (dirs.get(str(i)) or {}).get("dirs", [])
            rel = c["file"]
            inside = (not gate) or any(
                os.path.dirname(rel) == g or os.path.dirname(rel).startswith(g + "/")
                or (g == "" and "/" not in rel) for g in gate)
            if inside and st[2] < full:
                want.append((i, c))
    if a.limit:
        want = want[:a.limit]
    print(f"  {len(want)} case(s) to open up\n")

    groups = collections.OrderedDict()
    for i, c in want:
        groups.setdefault((c["project"], c["base_commit"]), []).append((i, c))

    kinds = collections.Counter()
    records = []
    for (project, commit), items in groups.items():
        root, err = R.checkout(a.repos, project, commit)
        if err:
            print(f"  SKIP {project} @ {commit[:10]}: {err}")
            continue
        WL._WEB_CACHE.clear()
        web = WL._web(root)
        rel_of = [os.path.relpath(p, root).replace(os.sep, "/")
                  for p in web.files]
        index = {r: fi for fi, r in enumerate(rel_of)}
        # (file, line) -> token sequence, built once per corpus
        seq_of = {}
        for fi, li, seq in web.lines:
            seq_of[(fi, li)] = seq

        for ci, c in items:
            rel, qname = c["file"], c["qname"]
            sym = text_of[ci] if ci < len(text_of) else ""
            gate = (dirs.get(str(ci)) or {}).get("dirs", [])
            extra = list(terms.get(str(ci), []))
            rec = {"instance_id": c["instance_id"], "project": project,
                   "file": rel, "qname": qname}

            fi = index.get(rel)
            if fi is None:
                rec["kind"] = "S4  not in the corpus at all"
                kinds[rec["kind"]] += 1
                records.append(rec)
                print(f"  {c['instance_id']:38s} S4  {rel} is not in web.files "
                      f"(walker skipped it, or it did not parse)")
                continue

            fmap = web.func_of(fi)
            short = qname.split(".")[-1]
            lines = [li for li, fn in fmap.items()
                     if fn == qname or fn.split(".")[-1] == short]
            tokens = set()
            for li in lines:
                tokens.update(seq_of.get((fi, li), ()))

            words = W.english_words(sym)
            words, _added = WL._expand_terms(words, web, extra)
            only, _named = web.scope_of(W.english_words(sym), symptom=sym)
            if gate:
                keep = {j for j, r in enumerate(rel_of)
                        if any(r == g or r.startswith(g + "/")
                               or (g == "" and "/" not in r) for g in gate)}
                only = keep or only
            in_scope = (only is None) or (fi in only)
            landed = web.land_english(words, only=only or None, hop=a.hop)
            hits = web.compose(landed, only=only or None, n=10 ** 7, run=8,
                               min_hit=1)
            in_file = [(sc, li) for sc, _w, _o, _y, hfi, li, _n in hits
                       if hfi == fi]
            in_func = [(sc, li) for sc, li in in_file if li in set(lines)]
            overlap = {t: round(float(landed[t]), 3) for t in tokens
                       if t in landed}
            #: ABOVE THE FLOOR, AND AN IDENTIFIER. `=`, `return` and `#num`
            #: are in `landed` for every query ever made, so counting them as
            #: "the seam reached this function" would make S1 unreachable.
            strong = {t: w for t, w in overlap.items()
                      if w >= 0.5 and t[:1].isalpha() and len(t) > 2}

            rec.update({"func_lines": len(lines), "func_tokens": len(tokens),
                        "landed_terms": len(landed),
                        "landed_in_function": overlap,
                        "landed_above_floor": strong,
                        "in_scope": bool(in_scope),
                        "scope_files": int(len(only) if only else len(web.files)),
                        "hit_lines_in_file": len(in_file),
                        "hit_lines_in_function": len(in_func),
                        "pool": present.get(c["instance_id"], (0, 0, 0))[2]})

            was_found = present.get(c["instance_id"], (False, 0, 0))[0]
            if was_found:
                # Only reachable through --ids. Saying "lost in the collapse"
                # about a case retrieval actually returned would be a lie.
                rec["kind"] = "PRESENT  (this case was found; not a seam case)"
            elif not in_scope:
                #: DECISIVE, AND IT OUTRANKS EVERY TOKEN COUNT BELOW.
                #:
                #: `compose` admits a line on `min_hit=1` -- ANY single landed
                #: token -- and the keyword floor puts `=` and `return` into
                #: `landed` for every query ever made. So if a file is in
                #: scope, some line of it comes back, always. Zero lines from
                #: the file is therefore not "it scored badly"; it means the
                #: file was never in `only`. That is the gate, not the seam.
                rec["kind"] = ("A   the file is NOT in scope for this run "
                               "(gate, not seam)")
            elif not lines:
                rec["kind"] = ("S3  func_of has no line for this name "
                               "(nested, decorated, or a name mismatch)")
            elif in_func:
                # CHECKED FIRST, BECAUSE IT IS DEFINITIVE. If lines of this
                # function came back from `compose` and the function is still
                # not in the pool, the seam did its job whatever the token
                # weights say -- the loss is downstream, in the collapse.
                rec["kind"] = "S3  composed, lost in the collapse to functions"
            elif not strong:
                rec["kind"] = ("S1  nothing above the floor landed in the "
                               "function")
            else:
                rec["kind"] = "S2  landed, but no line of it was composed"
            kinds[rec["kind"]] += 1

            print(f"\n  {c['instance_id']}")
            print(f"    {rel}::{qname}   {len(lines)} line(s), "
                  f"{len(tokens)} distinct token(s)")
            print(f"    scope: {len(only) if only else len(web.files)} file(s); "
                  f"this file is {'IN' if in_scope else 'NOT IN'} it"
                  f"   gate={gate if gate else '(none)'}")
            print(f"    {rec['kind']}")
            print(f"    landed {len(landed)} term(s); {len(overlap)} occur in "
                  f"this function, {len(strong)} of those ABOVE THE FLOOR"
                  + (f": {sorted(strong, key=lambda t: -strong[t])[:10]}"
                     if strong else " (the rest are keywords, operators, and "
                                    "the scope_vocab backoff)"))
            print(f"    compose returned {len(in_file)} line(s) from this file, "
                  f"{len(in_func)} from this function")

            if not strong and tokens:
                #: WHAT THE EXPANSION WOULD HAVE HAD TO PRODUCE. Rarest first,
                #: because a token in three files is what identifies a
                #: function and a token in three thousand is not.
                rare = sorted(
                    (t for t in tokens if t[:1].isalpha() and len(t) > 2),
                    key=lambda t: (len(web.post.get(t, ())), t))[:a.show]
                print(f"    the function is made of: {rare}")
                said = [w for w in W.english_words(sym)][:12]
                print(f"    the report gave the seam: {said}")
                rec["function_rare_tokens"] = rare
                rec["report_words"] = said

    print(f"\n{'=' * 72}\n  WHY THE SEAM CASES FAILED\n{'=' * 72}")
    for k, v in kinds.most_common():
        print(f"    {k:56s} {v:4d}")
    print("""
  HOW TO READ THIS
    S1 dominating  -> the expansion is the problem, and the printed pairs are
                      its specification: those identifiers had to be reachable
                      from those words and were not.
    S2 dominating  -> the words reach the function and the LINE SCORER buries
                      it. That is compose's thresholds and weighting, not the
                      seam.
    S3 dominating  -> nothing is wrong with retrieval at all; the target name
                      and `func_of` disagree, which is a collapse bug and is
                      cheap to fix.
    S4 at all      -> the corpus is not what the run thinks it is.
    A appearing    -> the file is not in scope in THIS run. If the case was
                      classified as seam earlier, dirs.json has been rebuilt
                      since the shards were written and the two no longer
                      agree -- rerun step 4, or diagnose against the shards
                      the current dirs.json produced.""")

    if a.out:
        json.dump({"counts": dict(kinds), "cases": records},
                  open(a.out, "w", encoding="utf-8"), indent=1)
        print(f"\n  wrote {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
