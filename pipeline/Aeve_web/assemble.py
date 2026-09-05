"""Build the model prompts from the extract, and score the replies.

THE ONE RULE THIS FILE EXISTS TO ENFORCE: a prompt is assembled only from
`fold`, `graph`, `src` and the issue text. `_want` -- the file and function the
maintainer actually changed -- is read by `score()` and by nothing else. A
subagent is handed a path to a prompt file and has no repository access, so
there is no route by which it can see an answer it was not given.
"""
import json, os, sys, glob

HERE = os.path.dirname(os.path.abspath(__file__))

#: THE CASE LIST IS A BENCHMARK FIXTURE, NOT A DEPENDENCY OF THE PIPELINE.
#:
#: This used to be `CASES = json.load(open(HERE/"cases50.json"))` at module
#: scope, in four files. Importing any of them on a machine without that
#: fixture raised, and every lookup went through `_cases()[id]`, so a repository
#: absent from the fixture could not be run through the pipeline AT ALL.
#: Measured cost: pointed at a real 33k-file checkout the scout could not be
#: invoked, and its two prompts had to be rebuilt by hand outside it.
#:
#: The env var names the file and it is read on FIRST USE, so a run driven by
#: (repo, report) -- which is what production is -- never touches it and never
#: needs it to exist.
_CASES_CACHE = None


def _cases():
    """id -> case dict, or {} when no benchmark fixture is configured."""
    global _CASES_CACHE
    if _CASES_CACHE is None:
        p = os.environ.get("AEVE_CASES") or os.path.join(HERE, "cases50.json")
        try:
            with open(p, encoding="utf-8") as fh:
                _CASES_CACHE = {c["id"]: c for c in json.load(fh)}
        except (OSError, ValueError):
            _CASES_CACHE = {}
    return _CASES_CACHE


def repo_of(case=None):
    """Where the corpus lives. AEVE_REPO wins; the old name still honoured."""
    r = os.environ.get("AEVE_REPO") or os.environ.get("L2D_REPO")
    if r:
        return r
    if case and case.get("project"):
        return os.path.join(HERE, "repos", case["project"].replace("/", "_"))
    return os.path.join(HERE, "repo")

TOPN = 10
POOLN = 50
FILES_KEEP = 5
BRIDGE_IDENTS = int(os.environ.get("BRIDGE_IDENTS", "600"))
#: A one-time, report-independent description of the project, written by a
#: model from the folder tree and the names the codebase uses. It is what
#: lets the bridge translate "users are accessing hidden tools" into
#: `allowlist`: WordNet cannot, because the connection is domain knowledge,
#: not language. Built once per repository and reused for every report.
PROFILE = os.environ.get("AEVE_PROFILE", "")
TREE_FACTS = int(os.environ.get("TREE_FACTS", "8"))


def load(stage):
    out = {}
    for f in sorted(glob.glob(f"{HERE}/{stage}/[0-9]*.json")):
        i = int(os.path.basename(f)[:3])
        try:
            d = json.load(open(f))
        except Exception:
            continue
        if d.get("ok"):
            out[i] = d
    return out


def norm_key(k):
    """`./file.py::fn` and `file.py::fn` are the same candidate. The map
    prints the root as `./`, and a model that copies it faithfully is right,
    not wrong."""
    k = str(k).replace("\\", "/")
    while k.startswith("./"):
        k = k[2:]
    return k


def reply(path):
    if not os.path.isfile(path):
        return None
    import re
    t = open(path, encoding="utf-8", errors="replace").read().strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", t, re.S)
    if m:
        t = m.group(1).strip()
    i, j = t.find("{"), t.rfind("}")
    if i < 0 or j <= i:
        return None
    try:
        d = json.loads(t[i:j + 1])
    except Exception:
        return None
    if isinstance(d, dict):
        for k, v in d.items():
            if isinstance(v, list):
                d[k] = [norm_key(x) if isinstance(x, str) else x for x in v]
            elif isinstance(v, dict):
                if isinstance(v.get("file"), str):
                    v["file"] = norm_key(v["file"])
                for b in (v.get("bugs") or []):
                    if isinstance(b, dict) and isinstance(b.get("file"), str):
                        b["file"] = norm_key(b["file"])
    return d


def bugs_of(g):
    """The list-of-bugs view of an answer, whichever schema it used: the
    new `{"bugs": [...]}`, or the old single `{file, line, ...}`."""
    if not isinstance(g, dict):
        return []
    if isinstance(g.get("bugs"), list):
        return [b for b in g["bugs"] if isinstance(b, dict)]
    return [g] if g.get("file") else []


def first_bug(g):
    b = bugs_of(g)
    return b[0] if b else {}


# --------------------------------------------------------------- stage 0 ---
def bridge_prompt(ext, path):
    head = [
        "A user wrote a bug report in their own words. The project spells",
        "things its own way. Your job is that translation and nothing else --",
        "you are not locating the bug.",
        "",
        "For each case:",
        "  REPORT   the issue as filed",
        "  DEAD     words a local search matched to no name at all (a hint",
        "           about where the gap is, not the whole gap -- a word can",
        "           match the WRONG name just as easily as none)",
        "  NAMES    identifiers in the region being searched",
        "",
        "Return TWO things per case.",
        "",
        "  restate  the report rewritten in THIS PROJECT'S language -- the",
        "           same complaint, said the way the codebase would say it.",
        "           This is fed to the project dictionary, so use the terms",
        "           the PROFILE gives, not the user's. 6-15 words.",
        "  names    identifiers from NAMES that the report is ABOUT, including",
        "           the machinery it implies: a report about a wrong value is",
        "           about whatever COMPUTES it; a report about reaching",
        "           something forbidden is about whatever DECIDES access.",
        "",
        "RULES",
        "  - return only strings appearing VERBATIM in that case's NAMES",
        "  - something you cannot place gets nothing; guessing costs the",
        "    caller more than silence does",
        "  - no generic plumbing (`run`, `get`, `data`, `value`) unless the",
        "    report is genuinely about it",
        "",
        'Reply with ONLY JSON:',
        '  {"0": {"restate": "...", "names": ["ident", ...]}, "1": {...}}',
        "  -- at most 12 names per case, best first.",
        "",
    ]
    if PROFILE and os.path.isfile(PROFILE):
        head += ["=" * 64, "PROJECT PROFILE", "=" * 64,
                 open(PROFILE, encoding="utf-8", errors="replace").read().strip(),
                 ""]
    blocks = []
    for i in sorted(ext):
        b = ext[i]["bridge"]
        ids = b["idents"][:BRIDGE_IDENTS]
        dead = ", ".join(b["dead"]) or "(none -- every word matched something)"
        blocks.append(f"{'='*64}\nCASE {i}\nREPORT: {_cases()[i]['symptom'][:2500]}\n"
                      f"DEAD:   {dead}\nNAMES:  {', '.join(ids)}\n")
    open(path, "w", encoding="utf-8").write("\n".join(head) + "\n".join(blocks))
    return os.path.getsize(path)


def bridge_admit(ext, rep):
    """Verbatim-in-scope only. A name the scope does not contain is a name the
    model invented, and admitting it would let stage 0 write into the corpus."""
    kept = drop = 0
    for i, d in ext.items():
        #: THE REWRITE IS NOT CHECKED AGAINST THE SCOPE. It is prose meant for
        #: the expander, which resolves every word against the dictionary
        #: itself -- a term the project does not speak simply lands nothing.
        #: Only the NAMES are admitted verbatim, because those bypass the
        #: dictionary and go straight in as identifiers.
        e = rep.get(str(i))
        if isinstance(e, dict):
            d["bridge"]["restate"] = str(e.get("restate") or "")[:400]
            rep[str(i)] = e.get("names") or []
        scope = set(d["bridge"]["idents"])
        ok = [x for x in (rep.get(str(i)) or []) if x in scope][:12]
        drop += len(rep.get(str(i)) or []) - len(ok)
        kept += len(ok)
        cd = f"{HERE}/work/{i:03d}"
        os.makedirs(cd, exist_ok=True)
        json.dump({"0": ok} if ok else {}, open(f"{cd}/llm.json", "w"))
    return kept, drop


# --------------------------------------------------------------- pass 0 ----
def fold_prompt(ext, path, big):
    head = [
        "Narrow a bug report to a few FILES.",
        "",
        "Each case gives the report and a map of where a local search found",
        "candidates: folder, file, how many candidates it holds, its best rank",
        "`#n`, and a few function names. No source.",
        "",
        "Read the report as expected vs observed and ask which component",
        "PRODUCES the thing that went wrong -- not which one shares its words.",
        "",
        f"Return at most {FILES_KEEP} files per case, best first.",
        "",
        'Reply with ONLY JSON: {"0": ["path/to/file.py", ...], ...}',
        "",
    ]
    blocks = [f"{'='*64}\nCASE {i}\nREPORT: {_cases()[i]['symptom'][:2500]}\n\n"
              f"{ext[i]['fold']}\n" for i in big]
    open(path, "w", encoding="utf-8").write("\n".join(head) + "\n".join(blocks))
    return os.path.getsize(path)


WEIGHTS = (4, 2, 1)


def reorder(ext, chosen, weights=WEIGHTS):
    """THE FOLD REORDERS, IT DOES NOT REMOVE -- and it INTERLEAVES.

    Laying the chosen files out end to end lets one big file eat the budget:
    on case 2 the fold picked the right file and the target still landed at
    position 76, outside the 50 pass 1 sees, because the files ranked ahead of
    it held more candidates than the whole window. Pure round-robin fixes that
    case and breaks case 7 (46 -> 66), whose answer is deep inside the file the
    model ranked FIRST. So the slots are shared out in proportion to the
    model's own ordering -- its first choice gets four per cycle, its second
    two, the rest one each.

        scheme                   top10   top20   top50
        file by file             11/14   13/14   13/14
        round robin 1:1          10/14   11/14   13/14
        weighted 4:2:1           11/14   13/14   14/14

    Same fifty functions' worth of budget, chosen differently: it costs nothing
    and lifts pass 1's ceiling from 93% to 100% on the cases measured.
    """
    import collections
    pools = {}
    for i, d in ext.items():
        order = d["order"]
        want = [str(f).replace("\\", "/") for f in (chosen.get(str(i)) or [])]
        byf = collections.OrderedDict((f, []) for f in want)
        rest = []
        for k in order:
            rel = k.split("::", 1)[0]
            for f in want:
                if rel.endswith(f) or f.endswith(rel):
                    byf[f].append(k)
                    break
            else:
                rest.append(k)
        head = []
        while any(byf.values()):
            for j, f in enumerate(byf):
                for _ in range(weights[min(j, len(weights) - 1)]):
                    if byf[f]:
                        head.append(byf[f].pop(0))
        pools[i] = head + rest
    return pools


# --------------------------------------------------------------- pass 1 ----
def graph_of(ext, i, keys, max_lines=4):
    """Slice the stored 400-function graph down to `keys`, keeping its shape.

    `max_lines` caps the DETAIL lines kept per function (decisions, vars,
    calls). Django and sympy functions carry far more predicates than L2D's:
    the uncapped slice was 8,900 tokens a case against L2D's 3,700, and most
    of the excess was the sixth and seventh guard of a validator. The graph is
    a map of what a function DECIDES, and past about four the extra lines say
    "this function decides a lot", which the first four already said."""
    want = set(keys)
    keep, cur_folder, cur_file, buf = [], None, None, []
    _emit, _n, cur_class = False, 0, None
    for ln in (ext[i].get("graph2") or ext[i]["graph"]).split("\n"):
        if ln and not ln.startswith(" "):
            cur_folder = ln.rstrip("/")
            buf = [ln]
            continue
        if ln.startswith("  ") and not ln.startswith("    "):
            cur_file = ln.strip()
            buf = buf[:1] + [ln]
            continue
        if ln.startswith("    ") and ln.strip().startswith("class "):
            cur_class = ln
            buf = buf[:2] + [ln]
            continue
        if (ln.startswith("      ") and not ln.startswith("        ")) or (
                ln.startswith("    ") and not ln.startswith("      ")):
            fn = ln.strip().split("(")[0].split()[0]
            rel = f"{cur_folder}/{cur_file}" if cur_folder != "." else cur_file
            emit = f"{rel}::{fn}" in want
            if emit:
                for b in buf:
                    if b not in keep:
                        keep.append(b)
                keep.append(ln)
            _emit, _n = emit, 0
            continue
        if ln.startswith("        ") and keep and _emit:
            if _n < max_lines:
                keep.append(ln)
                _n += 1
    return "\n".join(keep)


def p1_prompt(ext, pools, path, nvars=True):
    head = [
        "You are finding which function contains a bug.",
        "",
        "For each case: the report, and a GRAPH of candidate functions already",
        "narrowed by a local search. The graph shows each function's signature,",
        "its DECISIONS (predicates that could be mutated into a bug) and what",
        "each gates, the nouns it writes down (`vars`), and what it calls.",
        "`#n` is the local search's rank -- an opinion, often wrong, not an",
        "authority.",
        "",
        "Work like a debugger, not a search engine:",
        "  - read the report as expected vs observed and name the deviation",
        "  - find where that observable is PRODUCED, then work backwards",
        "  - a decision that gates nothing cannot produce a symptom",
        "  - prefer a decision whose mutation gives EXACTLY the deviation",
        "",
        f"Return the {TOPN} most likely FUNCTIONS per case, best first.",
        "",
        'Reply with ONLY JSON: {"0": ["file.py::func", ...], "1": [...]}',
        "Use the exact `file::function` strings implied by the graph.",
        "",
    ]
    blocks = []
    for i in sorted(pools):
        keys = pools[i][:POOLN]
        blocks.append(f"{'='*64}\nCASE {i}\nREPORT: {_cases()[i]['symptom'][:2500]}\n\n"
                      f"{graph_of(ext, i, keys)}\n")
    open(path, "w", encoding="utf-8").write("\n".join(head) + "\n".join(blocks))
    return os.path.getsize(path)


# ------------------------------------------------- pass 0+1 as one map -----
def tree_prompt(ext, path, cap=None):
    """ONE CALL INSTEAD OF TWO. The fold picks files, the graph then picks
    functions inside a 50-function window of those files -- two calls, and a
    window that has already lost one case. A complete directory -> file ->
    class -> method map of the SAME pool lets the model pick functions
    outright, with no window to fall outside of."""
    import sys
    here = os.path.dirname(os.path.abspath(__file__))
    eng = os.environ.get("AEVE_ENGINE") or next(
        (p for p in (os.path.join(os.path.dirname(here), "thinking"),
                     "/home/claude/work/thinking") if os.path.isdir(p)), here)
    sys.path[:0] = [eng, os.path.dirname(eng)]
    import cpg
    head = [
        "You are finding which function contains a bug.",
        "",
        "For each case: the report, then a MAP of every candidate a local",
        "search returned, as directory -> file -> class -> methods. `#n` is",
        "that search's rank -- an opinion, often wrong, not an authority.",
        "Methods listed under a class share that object's state.",
        "A module-level table (a dict, a config) lists some of its entries as",
        "key=value: the entries the search landed on, and the ones whose value",
        "differs from what sibling tables hold under the same key.",
        "A `! line N: ...` row under a file is a checkable fact computed from",
        "the repository about that line -- a value that disagrees with sibling",
        "tables, a literal where the codebase writes another, a path that does",
        "not exist. Evidence to weigh against the report, not a verdict.",
        "",
        "Read the report as expected vs observed, name the deviation, and ask",
        "which component PRODUCES the thing that went wrong -- not which one",
        "shares its words.",
        "",
        f"Return the {TOPN} most likely FUNCTIONS per case, best first.",
        "",
        'Reply with ONLY JSON: {"0": ["path/file.py::func", ...], ...}',
        "Build each key from the directory and file headers above the name.",
        "",
    ]
    blocks = []
    for i in sorted(ext):
        pool = [(k, n + 1) for n, k in enumerate(ext[i]["order"])]
        #: A FEW FACTS PER CASE, best-ranked files first. The map is the
        #: selective stage; fifty `!` rows would drown the names it exists to
        #: show. Two per file, `TREE_FACTS` per case.
        ff, rows, seen_f = {}, 0, set()
        for k in ext[i]["order"]:
            rel = k.split("::", 1)[0]
            if rel in seen_f:
                continue
            seen_f.add(rel)
            fx = (ext[i].get("file_facts") or {}).get(rel) or []
            if fx and rows < TREE_FACTS:
                ff[rel] = fx[:2]
                rows += len(ff[rel])
        blocks.append(f"{'='*64}\nCASE {i}\nREPORT: {_cases()[i]['symptom'][:2500]}"
                      f"\n\n{cpg.tree(pool, '', ext[i].get('meta'), cap=cap, facts=ff)}\n")
    open(path, "w", encoding="utf-8").write("\n".join(head) + "\n".join(blocks))
    return os.path.getsize(path)


# --------------------------------------------------------------- pass 2 ----
#: A TOKEN BUDGET PER CASE, NOT A CANDIDATE COUNT. The prompt used to be
#: built by concatenation -- ten units, whatever they cost -- and the cost was
#: found out afterwards (a packed run went 98k -> 563k before anyone looked).
#: The budget is the one number that decides how much of the chosen files is
#: visible, and everything below spends it deliberately, best region first.
P2_BUDGET_TOK = int(os.environ.get("P2_BUDGET_TOK", "4000"))
#: how the budget is shared between the files in order (first gets 4 parts,
#: second 2, the rest 1 each) -- the same 4:2:1 that `reorder` measured.
P2_SHARE = (4, 2, 2, 1, 1)
#: lines printed around a hot line
P2_HALO = 4

_WEB = {}


def _repo():
    return repo_of()


def _web():
    if "w" not in _WEB:
        import sys, io, contextlib
        eng = os.environ.get("AEVE_ENGINE") or next(
            (p for p in (os.path.join(os.path.dirname(HERE), "thinking"),
                         "/home/claude/work/thinking") if os.path.isdir(p)), HERE)
        sys.path[:0] = [eng, os.path.dirname(eng)]
        import web_locator as WL
        with contextlib.redirect_stdout(io.StringIO()):
            _WEB["w"] = WL._web(_repo())
    return _WEB["w"]


def p2_head(rnd, shared=False):
    lay = ([
        "This prompt has two halves. SOURCE prints every file once -- the",
        "regions the shortlist and the local search pointed at; `...` marks",
        "lines left out, and line numbers are the file's own. REPORTS then",
        "gives each case its bug report and the files to look in, best first.",
        "Answer every case. A file listed for one case is not evidence for",
        "another; use only the files that case names.",
    ] if shared else [
        "For each case: the report, then the source of the files that hold",
        "the candidates, best file first. Within a file the regions shown",
        "are the ones the shortlist and the local search pointed at; `...`",
        "marks lines left out. Line numbers are the file's own.",
    ])
    h = ["You shortlisted these functions. Now name the exact line.",
         ""] + lay + [
         "",
         "Method:",
         "  - restate the report as expected vs observed",
         "  - find the decision whose mutation produces exactly that",
         "  - if the report contains NUMBERS or a traceback, substitute them",
         "    and check the result reproduces the reported behaviour. That is",
         "    proof, not a guess -- prefer a line you can confirm this way",
         "",
         "Some lines carry a `# fact:` note underneath. Each is a checkable",
         "statement computed from the repository -- what other tables hold",
         "under the same key, what a path literal actually points at, what",
         "the codebase usually writes in that slot. A note is evidence to",
         "weigh against the report, not a verdict: a value that differs from",
         "its siblings is often correct. Where two candidates look alike,",
         "prefer the one whose facts contradict what the report expects.",
         "",
         "SAY WHEN YOU CANNOT PROVE IT. A verified answer is worth more than a",
         "confident guess, and a caller who cannot tell them apart has to",
         "check all of them -- which wastes exactly the time this saves. Set",
         '"confirmed": true ONLY when substituting values from the report',
         "reproduces the reported wrong behaviour. Otherwise false.",
         "",
         "A FILE CAN HOLD MORE THAN ONE DEFECT. Answer with a LIST, best",
         "first: the first entry is the line you believe the report is about;",
         "add further entries for every other line in the shown code that",
         "is wrong on its own terms (a second defect, or an alternative",
         "reading of the report), each with its own confirmed flag and one",
         "sentence of why. One entry is a fine answer when you see one bug.",
         ""]
    if rnd:
        h[0:1] = ["Another look at the cases you could not prove.",
                  "",
                  "Each case repeats your previous answer (unconfirmed). Below it",
                  "is MORE of the same files -- the regions you were not shown --",
                  "and then the next files from the local order. Look harder at",
                  "the file you chose before moving on; if nothing here is better,",
                  "keep the previous answer and leave confirmed false."]
    h += ['Reply with ONLY JSON, one list per case, best first:',
          '{"0": {"bugs": [{"file": "path.py", "line": 29, "confirmed": true,',
          '                 "why": "...", "fix": "..."},',
          '                {"file": "path.py", "line": 41, "confirmed": false,',
          '                 "why": "...", "fix": "..."}]}}', ""]
    return h


def _file_order(ext_i, r1_keys):
    """Files, best first: the shortlist's files weighted by position, then the
    rest of the pool's files by best rank. THE SHORTLIST REORDERS; THE
    BUDGET DECIDES WHAT IS VISIBLE. A unit-level guess can no longer hide
    the rest of its own file, and a file at pool rank 60 is reachable when
    the budget stretches that far."""
    import collections
    w = collections.Counter()
    for pos, k in enumerate(r1_keys):
        w[k.split("::", 1)[0]] += 1.0 / (pos + 1)
    order = [f for f, _ in w.most_common()]
    pool_files = []
    for k in ext_i["order"]:
        rel = k.split("::", 1)[0]
        if rel not in pool_files:
            pool_files.append(rel)
    #: THE SHORTLIST LEADS, THE LOCAL ORDER IS NOT LOCKED OUT. The
    #: shortlist's first file comes first; then the top two files of the
    #: local order that the shortlist did NOT name; then the shortlist's
    #: other files; then the rest of the pool. Measured: with the local
    #: files behind every named file, a target at pool rank 4 that the
    #: shortlist missed was never printed. Scoring the two orders against
    #: each other (1/rank x shortlist weight) was worse still -- the pool's
    #: rank-1 file is exactly the thing the shortlist exists to overrule.
    reserve = [f for f in pool_files[:2] if f not in order]
    out = order[:1] + reserve + order[1:]
    for rel in pool_files:
        if rel not in out:
            out.append(rel)
    return out


def _spans(ext_i, rel):
    """{key: (lo, hi)} 1-based inclusive line spans of this file's candidates,
    from the extract's own source listing."""
    out = {}
    for k, src in ext_i["src"].items():
        if k.split("::", 1)[0] == rel and src:
            out[k] = (src[0][0], src[-1][0])
    return out


def _regions(ext_i, rel, r1_keys, nlines, already):
    """Line numbers of `rel` in priority order:
       0  the units the shortlist named, in shortlist order
       1  a halo around every hot line of every candidate in the file
       2  the file's other candidates, in pool order
       3  everything else, top to bottom
    Lines in `already` (shown in an earlier round) come last of all."""
    spans = _spans(ext_i, rel)
    hot = ext_i.get("hot") or {}
    tiers = [[], [], [], []]
    for k in r1_keys:
        if k in spans:
            lo, hi = spans[k]
            tiers[0].extend(range(lo, hi + 1))
    #: THE STRUCTURAL NEIGHBOURHOOD, NOT A BLIND SLICE. `tsgraph.window`
    #: gives a hot line's own statement, one statement either side, and the
    #: head line of every enclosing construct (def, class, for, with, the
    #: table it sits in). A +-4 slice cut multi-line entries in half and
    #: showed unrelated neighbours; this shows what the grammar says is
    #: around the line. Falls back to the slice where no grammar is loaded.
    win = None
    try:
        import tsgraph
        win = tsgraph.window
    except Exception:                                          # noqa: BLE001
        pass
    path = os.path.join(_repo(), *rel.split("/"))
    #: HOT LINES ACROSS THE WHOLE FILE, BEST SCORE FIRST -- not candidate by
    #: candidate in dictionary order, which spent a small share on the first
    #: function's neighbourhood and never reached a better line further down.
    hl = []
    for k, lns in hot.items():
        if k.split("::", 1)[0] == rel:
            for x in lns:
                ln, sc = (x[0], x[1]) if isinstance(x, (list, tuple)) else (x, 0.0)
                hl.append((-float(sc), ln))
    for _s, ln in sorted(hl):
        w = win(path, ln) if win else []
        if not w:
            w = range(max(1, ln - P2_HALO), min(nlines, ln + P2_HALO) + 1)
        tiers[1].extend(w)
    for k in ext_i["order"]:
        if k in spans:
            lo, hi = spans[k]
            tiers[2].extend(range(lo, hi + 1))
    tiers[3].extend(range(1, nlines + 1))
    seen, out, late = set(), [], []
    for t in tiers:
        for ln in t:
            if ln in seen:
                continue
            seen.add(ln)
            (late if ln in already else out).append(ln)
    return out + late


def _print_file(rel, src, chosen, notes):
    """Contiguous blocks with `...` between them, facts under lines."""
    out = []
    prev = None
    for ln in sorted(chosen):
        if prev is not None and ln != prev + 1:
            out.append("       ...")
        out.append(f"{ln:>5}  {src[ln - 1]}")
        if ln in notes:
            out.append(f"       # fact: {notes[ln]}")
        prev = ln
    return out


def p2_prompt(ext, pools, r1, active, seen, rnd, path, prev=None,
              budget=P2_BUDGET_TOK, shared=False):
    """Round `rnd` of pass 2, FILE-FIRST.

    THE OLD JOINT: the shortlist returned unit keys and this printed the
    units. If the tree was right about the file and wrong about the region,
    the answer was never on the page -- measured as the single largest loss
    in a 20-case run (7 cases, all with the right file on screen). Now the
    shortlist decides the FILE ORDER and a token budget fills each file,
    best region first; the region the report is about is reachable whether
    or not the model named it.

    Round 0 spends the budget on the shortlist's files. Round 1, for the
    cases still unconfirmed, repeats the previous answer and spends a fresh
    budget on the regions of the same files NOT yet shown, then on the next
    files of the pool -- looking harder at the chosen file before moving
    on, which is what `confirmed: false` should cause and never did.
    """
    import sys
    try:
        eng = os.environ.get("AEVE_ENGINE") or next(
            (p for p in (os.path.join(os.path.dirname(HERE), "thinking"),
                         "/home/claude/work/thinking") if os.path.isdir(p)), HERE)
        sys.path[:0] = [eng, os.path.dirname(eng)]
        import evidence
        web = _web()
    except Exception:                                          # noqa: BLE001
        evidence, web = None, None
    root = _repo()
    shown, blocks, spent = {}, [], {}
    #: ONE FILE, ONE COPY, WHATEVER THE BATCH SIZE.
    #:
    #: Per case this printed the files that case's shortlist named -- so a
    #: module twenty reports all touch was printed twenty times. Measured on a
    #: 20-case run: 58% of the pass-2 payload was the same file printed again,
    #: `coupled_search.ts` ten times over. An agent reading the repository
    #: itself pays for a file ONCE however many reports it is answering, and
    #: that -- not a better index -- is why its cost per bug falls with batch
    #: size while this stayed flat.
    #:
    #: `shared=True` keeps the selection exactly as it was (same budget, same
    #: regions, per case) and changes only the LAYOUT: every distinct file is
    #: printed once with the union of the lines any case asked for, and each
    #: case becomes its report plus the list of files that serve it, in its
    #: own order. Nothing is shown to a case that was not selected for it, so
    #: `prompt_files` still holds and an answer still cannot name a file its
    #: own case never had.
    want, case_files = {}, {}
    for i in active:
        keys = [k for k in (r1.get(str(i)) or [])[:TOPN]]
        files = _file_order(ext[i], keys)
        if rnd and prev:
            #: ROUND 1 ORDER: the file the model chose and could not prove
            #: (the rest of it), then the files it has NOT SEEN AT ALL in the
            #: local order -- the map's misses become reachable -- then the
            #: remainder of the files it has seen.
            pf = first_bug(prev.get(str(i)) or {}).get("file")
            done = seen.get(i, {})
            unseen = [f for f in files if f not in done]
            rest = [f for f in files if f in done and f != pf]
            files = ([pf] if pf in done else []) + unseen + rest
        if not shared:
            blocks.append(f"{'='*64}\nCASE {i}\nREPORT: "
                          f"{_cases()[i]['symptom'][:2500]}\n")
        if rnd and prev and prev.get(str(i)) and not shared:
            g = first_bug(prev[str(i)])
            blocks.append(f"PREVIOUS ANSWER (unconfirmed): {g.get('file')}:{g.get('line')}"
                          f" -- {str(g.get('why', ''))[:300]}\n")
        left = budget * 4                       # chars
        got, printed = [], {}
        shares = list(P2_SHARE)
        fidx = 0
        for rel in files:
            if left < 400:
                break
            try:
                src = open(os.path.join(root, *rel.split("/")),
                           encoding="utf-8", errors="replace").read().splitlines()
            except OSError:
                continue
            already = seen.get(i, {}).get(rel, set())
            if len(already) >= len(src):
                continue                        # nothing of this file is left
            share = shares[min(fidx, len(shares) - 1)] / float(sum(shares))
            fidx += 1
            fbudget = max(600, int(budget * 4 * share)) if fidx < len(shares) else left
            fbudget = min(fbudget, left)
            order = _regions(ext[i], rel, keys, len(src), already)
            chosen, used = [], 0
            for ln in order:
                if rnd and ln in already and used > 0:
                    break                        # round 1: new regions only
                c = len(src[ln - 1]) + 8
                if used + c > fbudget:
                    break
                chosen.append(ln)
                used += c
            if not chosen:
                continue
            notes = {}
            if evidence is not None and web is not None:
                try:
                    notes = evidence.annotate(root, web, rel,
                                              [(ln, src[ln - 1]) for ln in sorted(chosen)])
                except Exception:                              # noqa: BLE001
                    notes = {}
            body = _print_file(rel, src, chosen, notes)
            cost = sum(len(x) + 1 for x in body)
            left -= cost
            if shared:
                want.setdefault(rel, set()).update(chosen)
                case_files.setdefault(i, []).append(rel)
            else:
                blocks.append(f"\n=== FILE: {rel} ===   "
                              f"({len(chosen)} of {len(src)} lines)")
                blocks.extend(body)
            printed[rel] = set(chosen)
            got.extend(k for k in keys if k.split("::", 1)[0] == rel)
        if not shared:
            blocks.append("")
        shown[i] = got
        spent[i] = budget * 4 - left
        for rel, lns in printed.items():
            seen.setdefault(i, {}).setdefault(rel, set()).update(lns)
    if shared:
        #: SOURCE FIRST, THEN THE REPORTS. A file is read once; the cases that
        #: need it point at it. Line numbers are still the file's own, so an
        #: answer is expressed the same way it always was.
        blocks = ["", "=" * 64, "SOURCE", "=" * 64]
        for rel in want:
            try:
                src = open(os.path.join(root, *rel.split("/")),
                           encoding="utf-8", errors="replace").read().splitlines()
            except OSError:
                continue
            chosen = sorted(want[rel])
            notes = {}
            if evidence is not None and web is not None:
                try:
                    notes = evidence.annotate(
                        root, web, rel, [(ln, src[ln - 1]) for ln in chosen])
                except Exception:                              # noqa: BLE001
                    notes = {}
            blocks.append(f"\n=== FILE: {rel} ===   "
                          f"({len(chosen)} of {len(src)} lines)")
            blocks.extend(_print_file(rel, src, chosen, notes))
        blocks += ["", "=" * 64, "REPORTS", "=" * 64]
        for i in active:
            blocks.append(f"{'='*64}\nCASE {i}\nREPORT: "
                          f"{_cases()[i]['symptom'][:2500]}\n")
            if rnd and prev and prev.get(str(i)):
                g = first_bug(prev[str(i)])
                blocks.append(f"PREVIOUS ANSWER (unconfirmed): "
                              f"{g.get('file')}:{g.get('line')}"
                              f" -- {str(g.get('why', ''))[:300]}\n")
            blocks.append("Look in these files, best first:")
            for rel in case_files.get(i, []):
                blocks.append(f"  FILE: {rel}")
            blocks.append("")
    open(path, "w", encoding="utf-8").write(
        "\n".join(p2_head(rnd, shared)) + "\n".join(blocks))
    return os.path.getsize(path), shown


def prompt_files(prompt_path):
    """{case id: {basenames the prompt actually showed}}.

    AN ANSWER NAMING A FILE THAT WAS NOT IN THE PROMPT DID NOT COME FROM THE
    PROMPT. Measured: a subagent told plainly not to read the repository did it
    anyway, and 4 of 19 "correct" answers named a file its prompt never
    contained -- with the exact planted line. Instructions are not a sandbox
    when the agent has file tools, so the check is mechanical and runs on every
    scoring pass. An answer that fails it is discarded, not argued with.
    """
    import re as _re
    out, cur = {}, None
    for line in open(prompt_path, encoding="utf-8", errors="replace"):
        m = _re.match(r"\s*CASE (\d+)\s*$", line)
        if m:
            cur = int(m.group(1))
            out.setdefault(cur, set())
            continue
        m = _re.match(r"=== FILE: (\S+)", line)
        if m and cur is not None:
            out[cur].add(os.path.basename(m.group(1)))
        #: THE SHARED LAYOUT PRINTS SOURCE ONCE AND REFERS TO IT PER CASE, so
        #: the check reads the reference, not the body. Same guarantee: a case
        #: is only credited with the files its own block points at.
        m = _re.match(r"\s+FILE: (\S+)", line)
        if m and cur is not None:
            out[cur].add(os.path.basename(m.group(1)))
    return out


# ----------------------------------------------------------------- score ---
def score(ext, r1, r2, pools):
    rows = []
    for i in sorted(ext):
        c = _cases()[i]
        want = ext[i]["_want"]
        wf = c["file"]
        g = (r2 or {}).get(str(i)) or {}
        got1 = (r1 or {}).get(str(i)) or []
        mf = str(g.get("file", "")).replace("\\", "/")
        f_ok = bool(mf) and (mf.endswith(wf) or wf.endswith(mf))
        fn_ok = f_ok and str(g.get("func", "")) in (c["qname"], "")
        l_ok = bool(f_ok and c["line"] and
                    abs(int(g.get("line", -10 ** 6)) - c["line"]) <= 1)
        rows.append({
            "id": i, "instance": c["instance_id"], "local": ext[i]["rank"],
            "in400": 0 < ext[i]["rank"] <= len(ext[i]["order"]),
            "p1": (got1.index(want) + 1) if want in got1 else 0,
            "file": f_ok, "line": l_ok, "conf": bool(g.get("confirmed")),
            "said": f"{mf}:{g.get('line', '-')}"})
    return rows


def report(rows):
    n = len(rows)
    f = lambda k: sum(1 for r in rows if r[k])
    out = [f"  cases                      {n}",
           f"  target in the 400 pool     {f('in400')}/{n}",
           f"  target in pass 1's ten     {f('p1')}/{n}",
           f"  correct FILE (Hit@1)       {f('file')}/{n}   "
           f"{f('file')/n:.1%}",
           f"  correct LINE (+-1)         {f('line')}/{n}"]
    cy = [r for r in rows if r["conf"]]
    cn = [r for r in rows if not r["conf"]]
    if cy:
        out.append(f"  claimed confirmed          {len(cy)}/{n}, right on file "
                   f"{sum(1 for r in cy if r['file'])}/{len(cy)}")
    if cn:
        out.append(f"  unconfirmed                {len(cn)}, right on file "
                   f"{sum(1 for r in cn if r['file'])}/{len(cn)}")
    return "\n".join(out)
