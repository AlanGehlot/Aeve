"""One knob at a time, against the same 20 cases. Nothing on disk changes:
every variant is a monkeypatch installed before the run and removed after."""
import json, os, sys, time, statistics, collections
import math as _math
from collections import defaultdict
from collections import defaultdict as _dd

try:
    from nltk.stem.snowball import SnowballStemmer as _SB
    _STEMMER = _SB("english")
    def STEM(w):
        return _STEMMER.stem(w) if w else w
except Exception:                                          # noqa: BLE001
    def STEM(w):
        #: Crude fallback so the knob still means something without nltk.
        for suf in ("ies", "es", "s", "ing", "ed"):
            if len(w) > 4 and w.endswith(suf):
                return w[: -len(suf)]
        return w

#: THE ENGINE HAS TWO LAYOUTS -- `c2e_web.py` beside this file (the container)
#: or one directory up (the repository, where this file sits in `thinking/`).
#: Put the file's own folder, `thinking/` under it, and its parent on the path,
#: and REMOVE-THEN-INSERT so a stale copy earlier on the path cannot shadow it
#: (`sys.path.insert` does nothing useful if the folder is already there).
for _d in (os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
           os.path.join(os.path.dirname(os.path.abspath(__file__)), "thinking"),
           os.path.dirname(os.path.abspath(__file__))):
    if os.path.isdir(_d):
        while _d in sys.path:
            sys.path.remove(_d)
        sys.path.insert(0, _d)
import c2e_web
import web_locator as WL
import prose as _prose
import swap as _swap
import meaning as _meaning
import hashlib as _hashlib
import time as _time
import cn_index as _cn_index
import conceptnet as _cn
import vocab as _vocab
import linker as _linker

#: THE CORPUS IS A PARAMETER, NOT A CONSTANT.
#:
#: A transfer test is only worth running if the SAME numbers run on the new
#: corpus -- refitting first and then measuring is the mistake the test exists
#: to catch. Nothing below the environment variables changes between projects.
_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.environ.get("RIG_ROOT") or os.path.join(_HERE, "L2D")
_CASES = os.environ.get("RIG_CASES", "inject/cases.json")
_SYMPT = os.environ.get("RIG_SYMPTOMS", "inject/symptoms.json")
_DIRSF = os.environ.get("RIG_DIRS", "inject/l2d/dirs.json")
_LLMF = os.environ.get("RIG_LLM", "llm_expansions.json")
def _find_conceptnet():
    """Where the English ConceptNet slice lives. NEVER a hardcoded absolute
    path -- the first version shipped Claude's own container path and crashed
    on the first real machine it ran on."""
    p = os.environ.get("RIG_CN") or os.environ.get("CN_PATH")
    if p:
        return p
    names = ("conceptnet-en.csv.gz", "conceptnet-assertions-5.7.0-en.csv.gz")
    roots = (_HERE, os.path.dirname(_HERE), os.getcwd(),
             "/mnt/user-data/uploads/Aeve")
    for r in roots:
        for n in names:
            q = os.path.join(r, n)
            if os.path.isfile(q):
                return q
    return os.path.join(os.path.dirname(_HERE), names[0])


CN_PATH = _find_conceptnet()
_ORDER_N = int(os.environ.get("RIG_ORDER_N", "400"))
def _load_cases():
    """Normalise both case formats to {id, file, qname, line}.

    ha_core's files carry `qname` dotted (`HabiticaCalendarEntity.get_recurrence_dates`)
    while `func_of` names a line by its INNERMOST def, so the ranker's key is
    `file::get_recurrence_dates`. Taking the last dotted segment is what makes
    the two agree; getting this wrong scores every case as a miss and looks
    exactly like a catastrophic regression.
    """
    #: A MISSING FIXTURE IS NOT AN ERROR. This raised at IMPORT time, so
    #: `import rig` -- and therefore the whole stage_b chain -- was impossible
    #: on any machine without a benchmark case file, including every real
    #: repository the tool is actually pointed at. Production input is
    #: (repo, report); the case list only exists to score a benchmark.
    try:
        with open(_CASES, encoding="utf-8") as _fh:
            raw = json.load(_fh)
    except (OSError, ValueError):
        return [], {}
    raw = raw if isinstance(raw, list) else raw.get("cases", raw)
    out, sym = [], {}
    for i, c in enumerate(raw):
        cid = c.get("id", i)
        out.append({"id": cid, "file": c["file"].replace("\\", "/"),
                    "qname": str(c.get("qname", "")).split(".")[-1],
                    #: A CASE NEED NOT CARRY A LINE. File-level ground truth
                    #: is a legitimate fixture -- a maintainer's fix names a
                    #: file, not always a line -- and `int(None)` made such a
                    #: file unloadable, so the whole harness refused to start
                    #: rather than scoring at file granularity.
                    "line": int(c["line"] or 0), "kind": c.get("kind", "")})
        if c.get("symptom"):
            sym[cid] = c["symptom"]
    return out, sym


CASES, _INLINE_SYM = _load_cases()
if _INLINE_SYM:
    SYMP = _INLINE_SYM
else:
    #: Same rule as the case list: a benchmark fixture, absent on a real run.
    try:
        with open(_SYMPT, encoding="utf-8") as _fh:
            SYMP = {d["id"]: d["symptom"] for d in json.load(_fh)}
    except (OSError, ValueError):
        SYMP = {}
DIRS = json.load(open(_DIRSF)) if os.path.isfile(_DIRSF) else {}

#: EXPANSION LIVES IN `expand.py`. It used to live here and be assigned over
#: `web_locator._expand_terms`, which meant expansion was decided by import
#: order: any caller that imported `web_locator` alone got the stub and no
#: warning. `rig` now sets the knobs and owns nothing else about it.
import expand


def _configure_expand():
    expand.configure(real=STATE.get("expand_real") or 0,
                     syn=STATE.get("expand_syn") or 0,
                     k=STATE.get("expand_k") or 6)

ORIG_COMPOSE = c2e_web.Web.compose
ORIG_STRUCT = c2e_web.Web.land_struct
ORIG_ODD = c2e_web.Web.oddity


def oddity(self, seq, min_seen=8, max_p=0.15):
    """`c2e_web.Web.oddity`, with the SUM made a choice instead of a default.

    The parts come from `Web.oddity_parts` -- one implementation, not a copy
    of it here that drifts. `odd_reduce` picks what the line's disagreement
    means (sum / max / mean / rate, see `Web.reduce_odd`); `odd_k` scales it;
    `odd_nums=0` switches the numeric-literal channel off.
    """
    parts, hits = self.oddity_parts(seq, min_seen=min_seen, max_p=max_p,
                                    nums=STATE.get("odd_nums", 1))
    sc = self.reduce_odd(parts, seq, STATE.get("odd_reduce", "sum"))
    k = STATE.get("odd_k")
    if k is not None:
        sc *= k
    return sc, hits


c2e_web.Web.oddity = oddity

STATE = {}                      # per-run knobs, CLEARED each run
INSTALLED = {"v": "none"}       # survives the clear -- see `compose`


def compose(self, landed, **kw):
    # SNAPSHOT ONCE, RESTORE EVERY RUN. `use_vocab_linkers` replaces
    # `contains`/`container` in place on a CACHED web, and `land_english`'s
    # `hop_contains` reads both -- so without this the vocab swap silently
    # survived into every later variant and made two runs of the same config
    # disagree (639 lines vs 586).
    if not hasattr(self, "_orig_contains"):
        self._orig_contains = self.contains
        self._orig_container = self.container
    if INSTALLED.get("v", "none") != STATE.get("vocab"):
        if STATE.get("vocab") is None:
            self.contains = self._orig_contains
            self.container = self._orig_container
        else:
            self.contains = self._orig_contains
            self.container = self._orig_container
            if STATE.get("linker_full"):
                # THE EXTENSIVE LINKER. `vocab.py` gave a component the names
                # it declares; this gives it everything it is ABOUT -- what it
                # defines, uses, calls, inherits from, and sets on self, with
                # imports and local constructors resolved. 501 components
                # against vocab.py's 237, and `build_players` finally contains
                # `ai` and `is_human`.
                if LNK.get("k") != (ROOT, STATE["vocab"]):
                    L = _linker.build(ROOT, verbose=False)
                    LNK.update(k=(ROOT, STATE["vocab"]),
                               v=L.vocab(hops=STATE["vocab"]))
                    LNK["L"] = L
                self.contains, self.container = LNK["v"]
            else:
                self.use_vocab_linkers(ROOT, hops=STATE["vocab"], verbose=False)
        INSTALLED["v"] = STATE.get("vocab")
    if STATE.get("cohere"):
        landed = cohere(self, landed, STATE["cohere"])
    for k in ("min_hit", "min_frac", "ctx", "min_gen", "gen_look"):
        if STATE.get(k) is not None:
            kw[k] = STATE[k]
    h = ORIG_COMPOSE(self, landed, **kw)
    h = rescore(self, h)
    STATE["_rows"] = h
    STATE["_web"] = self
    STATE.setdefault("_n", []).append((len(h), len(landed)))
    return h


def rescore(web, rows):
    """RE-DO `sc = w + 3.0 * odd` OUTSIDE compose, so every length term in it
    is a knob. `compose` already hands back `w` and `odd` separately, so
    nothing has to be recomputed from the line.

        w_mode  orig     w, as compose made it: raw / (1 + 0.06 * len)
                raw      the un-normalised sum -- length REWARDED
                per_hit  raw / number of matched tokens -- length-free
                per_tok  raw / length of line          -- length-free
    """
    mode = STATE.get("w_mode", "orig")
    mult = STATE.get("odd_mult", 3.0)
    mw = STATE.get("mean_w")
    ww = STATE.get("walk_w")
    if (mode == "orig" and mult == 3.0 and not mw and not ww
            and not STATE.get("odd_mode") and not STATE.get("force_rescore")):
        return rows
    if not hasattr(web, "_seqlen"):
        web._seqlen = {(fi, li): len(seq) for fi, li, seq in web.lines}
    qv = None
    if mw or ww:
        #: THE WHOLE LINE AGAINST THE WHOLE QUERY.
        #:
        #: Everything else here scores a line by summing independent token
        #: hits. This encodes the query as ONE direction and the line as ONE
        #: direction and compares them once, so a line is judged by its shape
        #: rather than by how many of the query's words it happens to contain.
        #: `meaning.Space` is deterministic -- the same word always gives the
        #: same value -- and derived from characters only, so it makes no
        #: assumption about the language.
        if not hasattr(web, "_mspace"):
            web._mspace = _meaning.build_cached(web, ROOT, verbose=False)
            web._seqtok = {(fi, li): seq for fi, li, seq in web.lines}
        if ww and not hasattr(web, "_walk"):
            #: WHERE THE CONTINUATION POINTS, not whether it is fluent.
            web._walk = _meaning.build_walk_cached(web._mspace, web, ROOT,
                                                   verbose=False)
            byfile = {}
            for (f2, l2, s2) in web.lines:
                byfile.setdefault(f2, []).append((l2, s2))
            for f2 in byfile:
                byfile[f2].sort()
            web._byfile = byfile
            web._filepos = {(f2, l2): i for f2, v in byfile.items()
                            for i, (l2, _s) in enumerate(v)}
        sp = web._mspace
        if ww and not hasattr(web, "_walk"):
            #: WHERE THE CONTINUATION POINTS, not whether it is fluent.
            web._walk = _meaning.build_walk_cached(sp, web, ROOT, verbose=False)
            byfile = {}
            for _k, (f2, l2, s2) in enumerate(web.lines):
                byfile.setdefault(f2, []).append((l2, s2))
            for f2 in byfile:
                byfile[f2].sort()
            web._byfile = byfile
            web._filepos = {(f2, l2): i for f2, v in byfile.items()
                            for i, (l2, _s) in enumerate(v)}
        #: THE QUERY ENTERS THROUGH THE SEAM, NOT AS ENGLISH.
        #:
        #: "circular imports" has no meaning vector -- the corpus never says
        #: those words, so they have no context and cannot have one. What the
        #: report DID reach is `landed`, so the query's direction in this
        #: project's space is the centroid of the tokens it landed on, weighted
        #: by how strongly it landed on them.
        lan = STATE.get("_landed") or {}
        ks = [t for t in lan if t in sp.index]
        qv = sp.bag(ks, [lan[t] for t in ks]) if ks else None
    out = []
    for sc, w, odd, why, fi, li, nh in rows:
        L = web._seqlen.get((fi, li), 1)
        # PRESERVE WHATEVER ELSE compose DID. `prefer` multiplies `sc` after
        # `w + 3*odd`, so rebuilding the score from `w` and `odd` alone threw
        # the path priority away and moved cases that had nothing to do with
        # length. Recover it as a ratio and re-apply it.
        base = w + 3.0 * odd
        factor = (sc / base) if abs(base) > 1e-12 else 1.0
        raw = w * (1.0 + 0.06 * L)
        if mode == "raw":
            wu = raw
        elif mode == "per_hit":
            wu = raw / max(1, nh if isinstance(nh, int) else len(nh or ()))
        elif mode == "per_tok":
            wu = raw / max(1, L)
        else:
            wu = w
        if mw and qv is not None:
            seq = web._seqtok.get((fi, li)) or ()
            toks = [t for t in seq if t in web._mspace.index]
            if toks:
                sp = web._mspace
                sim = max(0.0, float(sp.bag(toks) @ qv))
                #: APPLY TO `wu`, NOT `w`. `wu` is already derived from `w`
                #: above, so multiplying `w` here would change nothing -- a
                #: silent no-op of exactly the kind the shipped expander was.
                wu = wu * (1.0 + mw * sim)
        if ww and qv is not None:
            sp = web._mspace
            mode2 = STATE.get("walk_mode", "pred")
            wv = None
            if mode2 == "pred":
                wv = web._walk.predicted(web._seqtok.get((fi, li)) or (),
                                         look=int(STATE.get("walk_n", 10)))
            else:
                #: THE NEXT n LINES OF THE SAME FILE. Independent by
                #: construction -- it reads tokens this line does not contain.
                p = web._filepos.get((fi, li))
                if p is not None:
                    v = web._byfile.get(fi) or []
                    nx = []
                    for _l2, s2 in v[p + 1:p + 1 + int(STATE.get("walk_n", 3))]:
                        nx.extend(t for t in s2 if t in sp.index)
                    if nx:
                        wv = sp.bag(nx)
            if wv is not None:
                wu = wu * (1.0 + ww * max(0.0, float(wv @ qv)))
        if STATE.get("odd_mode") == "product":
            #: MATCH AND ANOMALY, NOT MATCH OR ANOMALY.
            #:
            #: `w + k*odd` is a disjunction: a line with no query match and a
            #: strange shape scores, and so does a line that matches and is
            #: perfectly ordinary. A planted bug is neither -- it is a line the
            #: report is ABOUT which the codebase also disagrees with.
            #:
            #: Case 11 is the argument. `expect` line 63 is (match 2.58, odd
            #: 1.12); the line that beats it in `_parse_program` is (match
            #: 6.05, odd 0.00). Added, 6.05 wins. Multiplied, the ordinary line
            #: keeps only its match and the anomalous one is lifted.
            sc2 = wu * (1.0 + mult * odd)
        else:
            sc2 = wu + mult * odd
        out.append((sc2 * factor, wu, odd, why, fi, li, nh))
    out.sort(key=lambda r: (web.is_test(r[4]), -r[0]))
    return out


_ORIG_BRIDGE = c2e_web.Web.bridge


def bridge(self, word, k=6):
    """CONCEPTNET IN PLACE OF WORDNET, everywhere `bridge` is consulted.

    `bridge` is not one call site. `land_english` uses it for rule two,
    `land_struct` widens every report word through it before touching
    `derive_bridge`, and `derive_bridge` itself is built on it -- so replacing
    the source here replaces the seam's whole synonym channel, which is what
    swapping ontologies actually means.

    MORPHOLOGY IS KEPT AND STILL RUNS FIRST. It depends on no package, it is
    the single most reliable part of the old bridge (`gives`/`give`), and
    ConceptNet's own `FormOf`/`DerivedFrom` edges agree with it rather than
    replacing it.

    RULE TWO IS UNCHANGED: an expansion survives only if this corpus speaks it.
    """
    src = STATE.get("bridge_src")
    if src not in ("conceptnet", "both"):
        return _ORIG_BRIDGE(self, word, k=k)
    ck = (src, word, k, bool(STATE.get("bridge_tight")))
    if ck in self._bridge:
        return self._bridge[ck]
    out = {}
    if src == "both":
        #: UNION, NOT REPLACEMENT. WordNet's synsets are tight and its
        #: hypernyms carry real structure; ConceptNet adds morphology and
        #: coverage of words WordNet has never heard of. Neither dominates, so
        #: take the max of the two and let rule two throw away the rest.
        out.update(_ORIG_BRIDGE(self, word, k=k * 2))
    for v in c2e_web._morph(word):
        if v != word and (v in self.vocab or v in self.whole):
            out[v] = max(out.get(v, 0.0), 0.9)
    net = _net(bool(STATE.get("bridge_tight")))
    for nb, s in sorted((net.get(word) or {}).items(), key=lambda kv: -kv[1]):
        if nb == word:
            continue
        if nb in self.vocab or nb in self.whole:
            out[nb] = max(out.get(nb, 0.0), s)
        if len(out) >= k * 3:
            break
    out = dict(sorted(out.items(), key=lambda kv: -kv[1])[:k])
    self._bridge[ck] = out
    return out


c2e_web.Web.bridge = bridge

LLM = json.load(open(_LLMF)) if os.path.isfile(_LLMF) else {}

SEAM = {}
PROSE = {}
LNK = {}
NET = {}
VOC = {}


def build_seam(web, under, stem):
    """REBUILD `whole` (word piece -> identifiers) with the two defects out.

    UNDERSCORE. `Web.build` guards the split with `if tok[0].isalpha()`, so
    every identifier beginning with `_` is never split into pieces and never
    reaches English at all. On L2D that silently excludes `_would_capture`,
    `_can_advance`, `_tokenize_content`, `_generate_internal`, `_node` -- five
    of the twenty targets are named in a way the seam cannot see.

    STEM. The index is keyed on the exact piece, so the report's `captures`
    misses the code's `capture` and `humans` misses `human` in `is_human`.
    Indexing the stem as well as the piece closes it from the index side; the
    query side is stemmed in `land_english` below.
    """
    key = (id(web), under, stem)
    if SEAM.get("key") == key:
        return SEAM["idx"]
    idx = _dd(set)
    for tok in web.vocab:
        if not any(c.isalpha() for c in tok):
            continue
        base = tok.lstrip("_") if under else tok
        if not base or not base[0].isalpha():
            continue
        keys = set()
        for p in c2e_web.split_ident(base):
            if p != tok:
                keys.add(p)
        if stem:
            for p in list(c2e_web.split_ident(base)) + [base]:
                sp = STEM(p)
                if sp and sp != tok:
                    keys.add(sp)
        for k in keys:
            if len(k) >= 3:
                idx[k].add(tok)
    SEAM.update(key=key, idx=idx)
    return idx


_ORIG_LE = c2e_web.Web.land_english


def land_english(self, words, only=None, **kw):
    out = _ORIG_LE(self, words, only=only, **kw)
    STATE["_words"] = [w.lower() for w in words]
    #: THE GATE IS THE SCOPE, AND THE SCOPE IS WHAT A MODEL SHOULD BE SHOWN.
    #: `only` is the set of files phase 1 will actually search. Nothing outside
    #: it can become a candidate, so offering those identifiers to a model
    #: costs tokens and can only mislead.
    STATE["_only"] = only
    STATE["_landed"] = out
    under, stem = STATE.get("seam_under"), STATE.get("seam_stem")
    if not (under or stem):
        return out
    idx = build_seam(self, bool(under), bool(stem))
    inside = self.scope_idents(only) if only else None
    w_seam = STATE.get("seam_w", 0.81)
    for w in words:
        w = w.lower()
        if len(w) < 3:
            continue
        for k in ({w, STEM(w)} if stem else {w}):
            for ident in idx.get(k, ()):
                if inside is not None and ident not in inside:
                    continue
                out[ident] = max(out.get(ident, 0.0), w_seam)
    lw = STATE.get("llm_w")
    if lw:
        # THE MODEL AS A VOCABULARY BRIDGE, NOT AS A LOCATOR.
        #
        # It is shown the report and the project's IDENTIFIER LIST -- no paths,
        # no structure, no source -- and asked which names the report is about.
        # That is the one step WordNet and ConceptNet cannot do: `bot` -> `ai`,
        # `hangs forever` -> `eof`, `circular imports` -> `lowlinks`. It is a
        # translation question, and the answer does not require seeing code.
        #
        # ADMITS, unlike `web_locator`'s `llm_boost`, which only re-weights
        # names already landed. The failures this is for are words that landed
        # NOTHING, and a re-weight of nothing is nothing.
        #: THE MODEL IS SHOWN THE IDENTIFIER LIST AND RETURNS IDENTIFIERS.
        #:
        #: Measured both ways. Asking for concepts instead (`cycle`, `graph`,
        #: `dag`) recovered NOTHING -- identical to lexical-only on every cut --
        #: because a project that calls it `strongconnect` and `lowlinks`
        #: speaks none of those words. The value is RECOGNITION: the model sees
        #: Tarjan's algorithm in the names it is actually written under. So the
        #: names it returns are real identifiers and are admitted as given.
        fill = STATE.get("llm_fill_only")
        for ident in (STATE.get("_llm") or ()):
            if ident not in self.vocab:
                continue
            if inside is not None and ident not in inside:
                continue
            if fill and ident in out:
                #: FILL THE EDGE, DO NOT OVERWRITE THE MIDDLE.
                #:
                #: `max(existing, 1.0)` raises every name the model mentions to
                #: the weight of a word the user typed -- including names the
                #: morphology/WordNet/ConceptNet chain had already landed at
                #: 0.3. That is the model REPLACING the chain, not supplementing
                #: it. With this on, the model can only add names nothing else
                #: reached, which is what an edge-filler means.
                continue
            out[ident] = max(out.get(ident, 0.0), lw)
    cw = STATE.get("cn_w")
    if cw:
        # CONCEPTNET, UNDER RULE TWO.
        #
        # A neighbour only counts if THIS REPOSITORY SPEAKS IT, and inside the
        # named component when there is one -- the same guard `land_english`
        # puts on WordNet. Without it `human -> church, library, park` lands
        # three files that have nothing to do with anything.
        #
        # The neighbour is landed both as a bare token and through the piece
        # index, so `bot -> robot` can still reach an identifier spelled
        # `robot_player` if the repo has one.
        net = _net()
        for w in words:
            w = w.lower()
            if len(w) < 3:
                continue
            for nb, s in _cn.bridge(net, w, STATE.get("cn_k", 12)).items():
                base = cw * s
                if base <= 0.0:
                    continue
                for ident in ({nb} | set(idx.get(nb, ()))):
                    if ident not in self.vocab:
                        continue
                    if inside is not None and ident not in inside:
                        continue
                    out[ident] = max(out.get(ident, 0.0), base)
    return out


_CN_WARNED = []


def _net(tight=False):
    """`tight` drops RelatedTo/HasContext/AtLocation and keeps only the
    relations that assert identity or kind. ConceptNet's RelatedTo is half the
    graph and it is associative, not synonymous: `human -> church, library,
    park` is true and useless to a code search."""
    k = "tight" if tight else "v"
    if k not in NET:
        if not os.path.isfile(CN_PATH):
            #: DEGRADE, DO NOT CRASH. ConceptNet is one of several bridges and
            #: measured +1 case; a missing data file must not take the whole
            #: run down, and must not do it silently either.
            if not _CN_WARNED:
                _CN_WARNED.append(1)
                print(f"  !! ConceptNet not found at {CN_PATH} -- the "
                      f"ConceptNet bridge is OFF for this run. Set RIG_CN to "
                      f"the .csv.gz to enable it.", flush=True)
            NET[k] = {}
            return NET[k]
        #: PARSE ONCE, EVER. MAP EVERY TIME.
        #:
        #: Measured on the real conceptnet-en.csv.gz -- 56.7 MB, 3,423,004
        #: lines, 673,643 terms, 3,461,240 edges:
        #:
        #:     _cn.load, the gz parse       19.7 s    +489 MB
        #:     pickle.load of that result    2.9 s    +552 MB
        #:     cn_index.Net(bin)             0.05 ms  +0.3 MB   <- this
        #:
        #: A harness that runs one process per case pays the first line 731
        #: times -- four hours of parsing -- or the second one: 35 minutes of
        #: unpickling and half a gigabyte of ANONYMOUS heap per process, which
        #: the OS can never reclaim and a second process cannot share.
        #:
        #: `cn_index` stores the same graph as sorted strings plus flat
        #: arrays, exactly like the corpus index. Nothing is decoded until it
        #: is asked for and the pages are clean and file-backed, so the cost
        #: is only what the query actually touches -- ~1 ms and ~15 MB for a
        #: typical 40-word bridge. One lookup costs ~18 us instead of ~2.5 us,
        #: which buys nothing back because a query makes a few dozen.
        #:
        #: Keyed on the FILE, not the corpus: `_cn.load` is called without
        #: `keep`, so the graph is corpus-independent and the old per-corpus
        #: key meant every case re-parsed from scratch.
        #:
        #: NEXT TO THE CORPUS INDEX, NOT IN THE REPO. It used to be
        #: `<this file's dir>/.fastcache`, which put a 40 MB cache inside a
        #: source tree AND keyed it on which copy of `rig` got imported --
        #: there are two on PYTHONPATH, so the winner decided whether the 20 s
        #: build had already happened. `~/.aeve/` is where `rust_compose` puts
        #: the corpus index, for the same reason: a cache belongs outside the
        #: thing it caches. `AEVE_CACHE` moves both.
        _cache = os.environ.get("AEVE_CACHE")
        tagd = (os.path.join(os.path.dirname(_cache.rstrip("\\/")), "cn")
                if _cache else
                os.path.join(os.path.expanduser("~"), ".aeve", "cn"))
        os.makedirs(tagd, exist_ok=True)
        try:
            _sig = f"{os.path.abspath(CN_PATH)}|{os.path.getmtime(CN_PATH)}|{k}"
        except OSError:
            _sig = f"{CN_PATH}|{k}"
        _tag = _hashlib.sha1(_sig.encode("utf-8", "replace")).hexdigest()[:16]
        _bin = os.path.join(tagd, f"cn-{_tag}.bin")
        _t0 = _time.perf_counter()
        if not os.path.isfile(_bin):
            print(f"  conceptnet: building the index from "
                  f"{os.path.basename(CN_PATH)} -- once, then never again",
                  flush=True)
            _raw = _cn.load(CN_PATH, rels=_cn.TIGHT if tight else None)
            _cn_index.build(_raw, _bin)
            del _raw
            print(f"  conceptnet: built in {_time.perf_counter() - _t0:.1f}s "
                  f"({os.path.getsize(_bin) / 1e6:.0f} MB)", flush=True)
            _t0 = _time.perf_counter()
        NET[k] = _cn_index.Net(_bin)
        print(f"  conceptnet: mapped {len(NET[k]):,} terms in "
              f"{(_time.perf_counter() - _t0) * 1000:.1f}ms", flush=True)
    return NET[k]


c2e_web.Web.land_english = land_english


def land_struct(self, words, only=None, weight=0.55):
    out = ORIG_STRUCT(self, words, only=only, weight=weight)
    drop = STATE.get("drop_w")
    if drop:
        out = {t: w for t, w in out.items()
               if not any(abs(w - weight * f) < 1e-6 for f in drop)}
    return out


def cohere(web, landed, keep_frac):
    """§4(c). Drop landed tokens whose CONTAINERS nobody else in the query
    reached. Each token votes for the places it lives; a token living only in
    places no other landed token touches came in on its own spelling."""
    votes = collections.Counter()
    for t in landed:
        for c in (web.container.get(t) or ()):
            votes[c] += 1
    if not votes:
        return landed
    sc = {}
    for t, w in landed.items():
        cs = web.container.get(t) or ()
        sc[t] = max((votes[c] for c in cs), default=0)
    order = sorted(landed, key=lambda t: (-sc[t], -landed[t]))
    keep = set(order[:max(8, int(len(order) * keep_frac))])
    return {t: w for t, w in landed.items() if t in keep}


c2e_web.Web.compose = compose
c2e_web.Web.land_struct = land_struct


def _gate_dirs(symptom, minlen=6):
    """Directories holding a DEFINITION named after a word in the report."""
    if "L" not in LNK or LNK.get("Lk") != ROOT:
        LNK["Lk"] = ROOT
        WL._stage("linker for gate_defs")
        LNK["L"] = _linker.build(ROOT, verbose=False)
        WL._stage(None)
        LNK["cx"] = {}
    L = LNK["L"]
    qs = {STEM(w.lower().strip(".,'\"!?")) for w in symptom.split()}
    qs = {w for w in qs if len(w) >= minlen}
    #: A NAME THAT POINTS AT ONE PLACE IS EVIDENCE. A NAME THAT POINTS
    #: EVERYWHERE IS NOT.
    #:
    #: Case 14 works because `autofix` names exactly one definition in the
    #: project, `lint_and_autofix`, and it is in `parser/`. Case 11 broke
    #: because `keyword` names definitions all over `codegen/`, `cli/` and
    #: `parser/`, so widening on it pulled `_gen_fn` (150 lines) into a gate
    #: the chooser had already got RIGHT -- it said `parser`, and it was
    #: correct. Widening on an ambiguous name is not new evidence, it is the
    #: loss of the evidence you had.
    per = defaultdict(set)
    for q, s in L.scopes.items():
        if s.kind == "module":
            continue
        pieces = {STEM(p.lower()) for p in c2e_web.split_ident(s.name.lstrip("_"))}
        for w in qs & pieces:
            per[w].add(os.path.dirname(s.file) or ".")
    cap = STATE.get("gate_defs_max", 2)
    out = set()
    for w, ds in per.items():
        if len(ds) <= cap:
            out |= ds
    return sorted(out)


_NQ_WARNED = []
def _fuse_runs(runs, how="max", k=60.0):
    """Fuse several readings of one report into one candidate set.

    `max` (CombMAX) IS ONLY SAFE IF THE RUNS ARE ON ONE SCALE, AND THEY ARE
    NOT. A candidate's score here is a sum over the tokens that landed on its
    lines, so a reading that lands more terms lifts EVERY function it touches.
    Comparing raw scores across readings therefore does not ask "which reading
    explains this function best" -- it mostly asks "which reading landed the
    most terms", and answers with that one for nearly every candidate. The
    other readings stop contributing, which is the opposite of fusing them.

    `rrf` compares ORDERINGS instead, so the scale cancels: a candidate scores
    sum(1 / (k + rank)) over the runs that returned it. It is the same
    argument, and the same operator, that `collapse="rrf"` already uses one
    level down to fuse the sum and max orderings of line scores -- those are
    on different scales for exactly the same reason.

    `k` damps the head: at k=60 the gap between rank 1 and rank 2 is small, so
    a candidate has to place well across SEVERAL readings to beat one that
    placed first under a single reading. Lower k makes it behave more like
    max, higher k more like a vote count.

    `sum` (CombSUM) is here because it is the third member of the family and
    the one the max was chosen over; it carries the length bias the docstring
    above warns about, and is offered so that claim stays measurable rather
    than remembered.

    The record kept for each candidate is the one from its best-scoring run,
    copied, so `why`, `file` and `line` still describe a reading that actually
    produced it -- only `score` becomes the fused value.
    """
    if how not in ("max", "rrf", "sum"):
        raise ValueError("swap_fuse must be max, rrf or sum (got %r)" % (how,))
    best = {}
    for got in runs:
        for key, v in got.items():
            cur = best.get(key)
            if cur is None or v.get("score", 0.0) > cur.get("score", 0.0):
                best[key] = v
    if how == "max":
        return best
    agg = dict.fromkeys(best, 0.0)
    for got in runs:
        #: TIES BROKEN BY KEY, NOT BY DICT ORDER. Two candidates on the same
        #: score would otherwise take their ranks from insertion order, and a
        #: fusion that depends on that is not reproducible between runs.
        order = sorted(got, key=lambda x: (-float(got[x].get("score", 0.0)), x))
        if how == "rrf":
            for r, key in enumerate(order, 1):
                agg[key] += 1.0 / (k + r)
        else:
            for key in order:
                agg[key] += float(got[key].get("score", 0.0))
    out = {}
    for key, v in best.items():
        w = dict(v)
        w["score"] = agg[key]
        out[key] = w
    return out


def run(label, func_p=None, **knobs):
    STATE.clear(); STATE.update(knobs)
    _configure_expand()
    if knobs.get("link_w") is not None:
        c2e_web.LINK_W = knobs["link_w"]
    else:
        c2e_web.LINK_W = 0.0
    ranks, pools, lines, present, orders, scopes = [], [], [], 0, [], []
    for c in CASES:
        i = c["id"]; e = DIRS.get(str(i)) or {}
        STATE["_n"] = []
        #: WHICH CASE IS SPEAKING. Needed by `bridge.py`, which has to
        #: attribute a `land_english` call to the report that caused it.
        STATE["_case"] = i
        STATE["_llm"] = (LLM.get(str(i)) or ()) if STATE.get("llm_w") else ()
        dirs = list(e.get("dirs") or ())
        #: `gate_defs` WIDENED A GATE THAT NO LONGER EXISTS. It appends the
        #: directories holding a definition named after a report word, which
        #: was a repair for the gate dropping the answer. On the soft path
        #: `dirs` is a multiplier, so the same directories are still worth
        #: naming -- they are evidence, not a widening -- and dropping them
        #: silently turned a measured knob into a no-op.
        if knobs.get("gate_defs"):
            # THE GATE ONLY LOOKS AT FILE NAMES. `web_locator` widens the
            # directory gate with "any file whose NAME carries a query term",
            # which is why case 14 is lost: the chooser answered `codegen` for
            # "the autofix pass skips the very first line", the bug is in
            # `parser/linter.py`, and no FILE is called `autofix` -- but the
            # FUNCTION is. `lint_and_autofix` is a definition the linker knows
            # about, and a definition named after the report is at least as
            # good evidence as a file named after it.
            dirs = dirs + _gate_dirs(SYMP[i])
        nq = int(knobs.get("nquery") or 1)
        if nq > 1:
            #: SEVERAL READINGS OF THE REPORT, EACH RUN WHOLE, THEN FUSED.
            #: `extra_terms` with `expand=False` swaps the term list without
            #: touching the gate -- the gate still comes from the original
            #: symptom, so every reading searches the same files and the pools
            #: stay comparable.
            #:
            #: `swap_fuse` picks the operator; see `_fuse_runs`. The default
            #: stays "max" so this changes nothing until it is measured.
            web0 = WL._web(ROOT)
            qs = _swap.queries(web0, c2e_web.english_words(SYMP[i]), STEM,
                               n=nq, k=int(knobs.get("swap_k", 3)))
            runs = []
            for q in qs:
                STATE["_n"] = []
                got, *_ = WL.candidate_functions(
                    ROOT, SYMP[i], dirs=dirs,
                    prefer=list(e.get("prefer") or ()),
                    expand=False, extra_terms=q)
                runs.append(got)
            cands = _fuse_runs(runs, STATE.get("swap_fuse", "max"),
                               float(STATE.get("swap_rrf_k", 60.0)))
            #: `collapse` WOULD UNDO THE FUSION, SILENTLY. The block below
            #: rebuilds every score from `STATE["_rows"]`, and with several
            #: readings `_rows` holds only the LAST one -- so a non-default
            #: collapse throws the fused score away and re-ranks on one
            #: reading. Say so rather than reporting a fusion that did not
            #: survive.
            if STATE.get("collapse") not in (None, "sum") and not _NQ_WARNED:
                _NQ_WARNED.append(1)
                print(f"  !! nquery={nq} with collapse="
                      f"{STATE.get('collapse')!r}: the collapse re-scores from "
                      f"the LAST reading's rows and discards the fusion. Use "
                      f"collapse=None (or 'sum') while nquery > 1.", flush=True)
        else:
            #: THE MODEL'S WORDS GO IN BEFORE THE EXPANDER, NOT AFTER IT.
            #:
            #: `_llm` was only ever admitted inside `land_english` -- after
            #: `_expand_terms` had already run -- so a name the bridge
            #: recovered (`allowlist`) landed as itself and nothing else. The
            #: expander is what walks a name into the project's own
            #: neighbourhood (`whole`, morphology, WordNet, ConceptNet), and
            #: the bridge's output is exactly the input that most needs it.
            #: Passed as `extra_terms` with expansion ON, the report and the
            #: translation are widened by the same machinery.
            #: THE REPORT, RESTATED IN THE PROJECT'S OWN WORDS.
            #:
            #: The dictionary expands whatever it is given, so giving it the
            #: user's vocabulary expands the user's vocabulary. "chatting
            #: forever without paying" has no path to `quota` through
            #: morphology, WordNet or ConceptNet -- the link is domain
            #: knowledge. The bridge, holding the project profile, restates
            #: the complaint the way the codebase would; that sentence is
            #: appended to the query so the expander walks from the project's
            #: terms outward. The original words are KEPT: a restatement is
            #: another reading, never a replacement.
            _sym = SYMP[i]
            _re_ = (LLM.get("restate") or {}).get(str(i)) if isinstance(
                LLM.get("restate"), dict) else None
            if _re_:
                _sym = f"{_sym} {_re_}"
            cands, *_ = WL.candidate_functions(
                ROOT, _sym, dirs=dirs,
                prefer=list(e.get("prefer") or ()),
                extra_terms=list(STATE.get("_llm") or ()) or None)
        #: THE COLLAPSE COMES FIRST, THEN THE MULTIPLIERS. `collapse` used to
        #: run LAST and rebuild `cands` from the raw rows, which silently threw
        #: away `name_w`, `prose_w` and `ctx_w` -- every non-sum collapse was
        #: measured without the multipliers the sum had, and lost. Now the
        #: per-candidate line scores are gathered once, the aggregate is
        #: chosen, and the multipliers apply to whatever was chosen.
        web = STATE["_web"]
        g = {}
        for sc, w, odd, why, fi, li, nh in STATE["_rows"]:
            fn = web.func_of(fi).get(li, "")
            if not fn:
                continue
            rel = os.path.relpath(web.files[fi], ROOT).replace(os.sep, "/")
            g.setdefault(f"{rel}::{fn}", []).append(sc)
        col = STATE.get("collapse")
        if col and col != "sum":
            if col in ("rrf", "sum+max"):
                #: COVERAGE AND PEAK ARE DIFFERENT QUESTIONS. Neither wins.
                #: The sum asks "how much of this function does the report
                #: explain"; the max asks "does this function contain ONE
                #: line the report explains" -- which is what a planted bug
                #: IS. They are on different scales, so reciprocal-rank
                #: fusion combines the two ORDERINGS instead.
                tot = {k: sum(v) for k, v in g.items()}
                pk = {k: max(v) for k, v in g.items()}
                kk = STATE.get("rrf_k", 20.0)
                r1 = {k: i for i, k in enumerate(sorted(tot, key=lambda x: -tot[x]), 1)}
                r2 = {k: i for i, k in enumerate(sorted(pk, key=lambda x: -pk[x]), 1)}
                lam = STATE.get("rrf_lambda", 1.0)
                for k, v in cands.items():
                    if k in g:
                        v["score"] = 1.0 / (kk + r1[k]) + lam / (kk + r2[k])
            elif col == "bm25":
                bq = STATE.get("bm25_b", 0.75)
                avg = sum(len(v) for v in g.values()) / max(1, len(g))
                for k, v in cands.items():
                    if k in g:
                        v["score"] = sum(g[k]) / (1.0 - bq + bq * len(g[k]) / avg)
            else:
                f = {"max": max, "mean": lambda v: sum(v) / len(v),
                     "top3": lambda v: sum(sorted(v, reverse=True)[:3]),
                     "top5": lambda v: sum(sorted(v, reverse=True)[:5])}[col]
                for k, v in cands.items():
                    if k in g:
                        v["score"] = f(g[k])
        if func_p:
            #: NORMALISE BY THE LINES THAT SCORED, NOT THE LINES ADMITTED.
            #: `min_hit=1` admits a line on a floor token at score 0.00, so a
            #: 56-line data table was divided by sqrt(56) for two lines of
            #: real evidence and sank from rank 66 to 146. A line that
            #: contributed nothing to the sum should not count against it.
            for k, v in cands.items():
                n_real = sum(1 for x in g.get(k, ()) if x > 1e-9) or 1
                v["score"] /= n_real ** func_p
        pw = STATE.get("prose_w")
        if pw:
            # THE REPO'S OWN ENGLISH, AS A MULTIPLIER.
            #
            # `is_human` is reachable from `humans` only once the seam is
            # fixed; "the later slots are computer-controlled. Human players
            # roll with Space/click" is reachable from nothing at all, because
            # tokenisation never sees line 7 of `ludo/main.py`. This asks each
            # candidate what fraction of the report its own prose speaks.
            #
            # INTERLINKED WITH THE LINKER, when `prose_link` is on: prose
            # agreement only counts where the component's VOCABULARY was also
            # reached, so a docstring that happens to share a word with the
            # report cannot carry a function the query never otherwise touched.
            web = STATE["_web"]
            if PROSE.get("k") != id(web):
                PROSE.update(k=id(web),
                             v=_prose.build_fast(web, ROOT, verbose=False))
            per, _idx = PROSE["v"]
            qs = {_prose._stem(w) for w in STATE.get("_words", ()) if len(w) > 2}
            lk = STATE.get("prose_link")
            if lk:
                if VOC.get("k") != id(web):
                    VOC.update(k=id(web), v=_vocab.build(ROOT, verbose=False))
                contains, _ct = VOC["v"]
            for k, v in cands.items():
                cov = _prose.coverage(per, k, qs)
                if not cov:
                    continue
                if lk:
                    nm = k.rsplit("::", 1)[-1]
                    voc = contains.get(nm) or ()
                    reach = (sum(1 for w in voc if w in STATE.get("_landed", {}))
                             / len(voc)) if voc else 0.0
                    cov *= (1.0 - lk) + lk * min(1.0, reach * 3.0)
                v["score"] *= (1.0 + pw * cov)
        cw2 = STATE.get("ctx_w")
        if cw2:
            # THE LINKER, ASKED AT THE LEVEL THAT MATTERS.
            #
            # `link_relevance` multiplies a LINE by how much of its container's
            # vocabulary the query reached, and it saturates -- every line in a
            # relevant function gets the same nudge. The question a ranker
            # actually needs is about the CANDIDATE: of everything this
            # function is about -- what it defines, uses, calls, inherits, and
            # sets on self, one hop through its callees -- how much did the
            # report reach? That is what tells the `index` in Parser from the
            # `index` in Inventory.
            web = STATE["_web"]
            if LNK.get("Lk") != ROOT:
                LNK["Lk"] = ROOT
                LNK["L"] = _linker.build(ROOT, verbose=False)
                LNK["cx"] = {}
            L = LNK["L"]
            cx = LNK["cx"]
            landed = STATE.get("_landed", {})
            hops = STATE.get("ctx_hops", 1)
            for k, v in cands.items():
                if k not in cx:
                    cx[k] = L.context(k, hops=hops)
                ctx = cx[k]
                if not ctx:
                    continue
                reach = sum(landed.get(w, 0.0) for w in ctx) / len(ctx)
                v["score"] *= (1.0 + cw2 * min(1.0, reach * 4.0))
        nw = STATE.get("name_w")
        if nw:
            # THE CANDIDATE'S OWN NAME IS NOT ORDINARY VOCABULARY.
            #
            # `captures` reaching the token `_would_capture` buys one line one
            # token's worth of weight, and the function's score is a sum over
            # eleven lines -- so naming the answer outright is worth less than
            # a long function mentioning `self` repeatedly. A query word that
            # matches the DEFINITION's name is a different kind of evidence
            # from one that matches something used inside it.
            #
            # MULTIPLIES. Presence cannot move.
            qs = {STEM(w) for w in STATE.get("_words", ())}
            for k, v in cands.items():
                nm = k.rsplit("::", 1)[-1].lstrip("_")
                pieces = {STEM(p) for p in c2e_web.split_ident(nm)} | {STEM(nm)}
                hit = len(qs & pieces)
                if hit:
                    v["score"] *= (1.0 + nw * hit)
        want = f'{c["file"]}::{c["qname"]}'
        keys = [k.replace("\\", "/") for k, _ in
                sorted(cands.items(), key=lambda kv: -kv[1].get("score", 0.0))]
        pools.append(len(keys))
        #: THE WINDOW IS A GATE, AND IT BINDS. Measured on SWE-bench Lite
        #: held-out, the targets of two lost cases rank 461 and 916 of five to
        #: six thousand candidates -- inside the pool, outside this cut. The
        #: tree pass costs about 13 tokens a candidate, so widening it is
        #: affordable in a way that widening a source-bearing pass is not.
        orders.append(keys[:_ORDER_N])
        scopes.append(STATE.get("_only"))
        lines.append(max((x[0] for x in STATE["_n"]), default=0))
        r = keys.index(want) + 1 if want in keys else 0
        present += bool(r)
        ranks.append(r if r else len(keys) + 1)
    d = dict(label=label, presence=present,
             lines=int(statistics.median(lines)),
             funcs=int(statistics.median(pools)),
             med=int(statistics.median(ranks)),
             top1=sum(1 for r in ranks if r <= 1),
             top5=sum(1 for r in ranks if r <= 5),
             top10=sum(1 for r in ranks if r <= 10),
             top20=sum(1 for r in ranks if r <= 20), ranks=ranks,
             orders=orders, scopes=scopes)
    print(f"  {label:34s} {d['presence']:>5}/20 {d['lines']:>7} {d['funcs']:>6} "
          f"{d['med']:>5} {d['top1']:>4} {d['top5']:>4} {d['top10']:>5} {d['top20']:>5}",
          flush=True)
    return d
