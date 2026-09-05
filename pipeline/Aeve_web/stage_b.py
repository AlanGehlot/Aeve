"""One corpus build per case: phase 1, the extract, AND the bridge's input.

WHY THEY ARE ONE STEP. Each needs the repository checked out at that case's
commit and the dictionary built over it -- 60 to 300 seconds, and by far the
most expensive thing in the run. Three passes would pay that three times for
material all available the moment the web exists. So the case is built once
and everything phase 1 can say about it is written down before the tree moves.

WHAT COMES OUT
  pool/order    the ranked candidates and the target's rank in the FULL list
  fold, graph   the map and the decision graph, for passes 0 and 1
  src           the source of the top KEEP, for pass 2's rounds
  bridge        the scope's identifier list and the words that landed nothing

THE TARGET IS NEVER IN A PROMPT. It is written to `_want`, which the scorer
reads and the prompt assembler never touches.
"""
import contextlib, io, json, os, re, sys
#: WHERE THE ENGINE IS. `AEVE_ENGINE` if set; else the `thinking/` folder
#: beside this harness's parent (D:\Aeve\l2d_harness -> D:\Aeve\thinking);
#: else the container layout. Both the folder and its parent go on the path,
#: because `c2e_web.py` lives at the repository root and the rest in
#: `thinking/`.
def _engine():
    """The folder holding `rig.py`.

    THIS FILE'S OWN DIRECTORY IS TRIED FIRST, and that ordering is the whole
    point. The list used to start at a GUESS -- a sibling `thinking/`, then a
    hardcoded container path -- and `sys.path[:0]` puts the winner AHEAD of
    everything, so a module sitting beside its engine still imported a
    different, older engine from wherever the guess happened to land. Measured
    while moving the engine: `Aeve_web/meta.py` imported `rig.py` from a stale
    tree and died on a fixture that the local copy no longer requires.

    `AEVE_ENGINE` still wins when set, because an explicit override should.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    for cand in (os.environ.get("AEVE_ENGINE"),
                 here,
                 os.path.join(os.path.dirname(here), "thinking"),
                 os.path.join(os.path.dirname(here), "engine"),
                 os.path.join(os.path.dirname(here), "pipeline"),
                 "/home/claude/work/thinking"):
        if cand and os.path.isfile(os.path.join(cand, "rig.py")):
            return cand
    raise SystemExit("set AEVE_ENGINE to the folder holding rig.py")
W = os.path.dirname(_engine())
sys.path[:0] = [_engine(), W]
os.chdir(W)
KEEP = int(os.environ.get("SWE_KEEP", "400"))
out = os.environ["SWE_OUT"]
root = os.environ["RIG_ROOT"]
import rig, best_cn, cpg, hybrid, c2e_web, web_locator as WL

dead, idents = {}, set()
_orig = c2e_web.Web.land_english
_raw = rig._ORIG_LE


#: A WORD THAT LANDS EVERYWHERE IS AS DEAD AS ONE THAT LANDS NOWHERE.
#:
#: This asked "did `w` land any identifier at all", with `only` as the gate's
#: scope. Once the gate became a multiplier `only` is empty, the question is
#: asked against the whole corpus, and the answer is always yes -- `security`
#: lands 435 identifiers, `zooming` 256. `dead` was empty for 20 cases out of
#: 20 and the vocabulary bridge never fired, on any corpus, all day.
#:
#: The test that survives having no gate is CONCENTRATION. A report word is
#: useful when the places it reaches are FEW: `allowlist` names one component,
#: `hidden` names three hundred. So a word is flagged when the files its
#: landed identifiers touch exceed a share of the corpus -- it carries no
#: location, whatever its dictionary entry says.
DIFFUSE = float(os.environ.get("SWE_DIFFUSE", "0.10"))


def _spread(web, landed):
    """Share of the corpus the landed identifiers touch."""
    fs = set()
    for t in landed:
        for fi, _li in (web.post.get(t) or ()):
            fs.add(fi)
    return len(fs) / max(1, len(web.files))


def spy(self, words, only=None, **kw):
    r = _orig(self, words, only=only, **kw)
    #: THE VOCABULARY THE BRIDGE SWAPS INTO. With a gate this was the scope's
    #: identifiers; with no gate there is no scope, so it is the identifiers
    #: of the files the query actually reached -- the same evidence the
    #: directory prior uses, at file granularity.
    inside = self.scope_idents(only) if only else None
    if inside is None and r:
        by = {}
        for t in r:
            for fi, _li in (self.post.get(t) or ()):
                by[fi] = by.get(fi, 0) + 1
        top = sorted(by, key=lambda f: -by[f])[:40]
        keep = set(top)
        inside = {t for t in self.vocab
                  if any(fi in keep for fi, _ in (self.post.get(t) or ())[:200])}
    idents.update(x for x in (inside or ())
                  if len(x) > 2 and re.match(r"^[A-Za-z_]", x))
    for w in words:
        w = str(w).lower()
        if len(w) < 3 or not w.isalpha() or w in dead:
            continue
        with contextlib.redirect_stdout(io.StringIO()):
            solo = _raw(self, [w], only=only)
        if not solo or _spread(self, solo) > DIFFUSE:
            dead[w] = True
    return r


buf = io.StringIO()
knobs = dict(best_cn.BEST)
if os.environ.get("SWE_LLM"):
    knobs["llm_w"] = 1.0
    knobs["llm_fill_only"] = 1
else:
    c2e_web.Web.land_english = spy
#: THE REAL QUERY EXTENSION, off by default. `expand_terms` in rig.py is a
#: no-op unless this is set -- it then walks the project dictionary: a report
#: word reaches the identifiers built from it (`whole`) and the synonyms this
#: corpus speaks (`bridge`: morphology -> WordNet -> ConceptNet).
if os.environ.get("SWE_EXPAND"):
    knobs["expand_real"] = 1
    knobs["expand_k"] = int(os.environ.get("SWE_EXPAND_K", "6"))
    knobs["expand_syn"] = int(os.environ.get("SWE_EXPAND_SYN", "0"))
#: ANY OTHER KNOB, for a comparison run: `SWE_KNOBS='{"odd_mode":"product"}'`.
#: `func_p` is `rig.run`'s own argument, so it has its own variable.
knobs.update(json.loads(os.environ.get("SWE_KNOBS", "{}")))
_fp = float(os.environ.get("SWE_FUNC_P", "0") or 0) or None
try:
    with contextlib.redirect_stdout(buf):
        d = rig.run("swe", func_p=_fp, **knobs)
        web = WL._web(root)
        try:
            import linker
            link = linker.build(root, verbose=False)
        except Exception:
            link = None
finally:
    c2e_web.Web.land_english = _orig

c = rig.CASES[0]
keys = d["orders"][0]
#: WHICH LINES OF EACH CANDIDATE THE REPORT ACTUALLY REACHED, best first.
#: The map (meta.py) uses it to choose which of a table's entries to print:
#: the ones the search landed on are the ones a reader should see.
hot = {}
for sc, w, odd, why, fi, li, nh in rig.STATE.get("_rows", ()):
    if sc <= 1e-9:
        continue
    fn = web.func_of(fi).get(li, "")
    if not fn:
        continue
    rel = os.path.relpath(web.files[fi], root).replace(os.sep, "/")
    hot.setdefault(f"{rel}::{fn}", []).append((round(sc, 2), li + 1))
#: kept WITH the score, so a prompt builder can order hot lines across a
#: whole file rather than per candidate in dictionary order
hot = {k: [[ln, _s] for _s, ln in sorted(v, reverse=True)[:8]] for k, v in hot.items()}
full = [(k, n + 1) for n, k in enumerate(keys)]
head = full[:KEEP]
src, notes, file_facts = {}, {}, {}
import evidence
for k, _r in head:
    try:
        src[k] = hybrid.func_source(root, k)
    except Exception:
        src[k] = []
    #: CROSS-FILE FACTS ABOUT THE SHOWN LINES -- what sibling tables hold
    #: under the same key, what a path literal actually points at, what the
    #: corpus writes in this slot. Computed here, once, from the corpus;
    #: pass 2 prints them under the line. See `evidence.py`.
    try:
        n = evidence.annotate(root, web, k.split("::", 1)[0], src[k])
        if n:
            notes[k] = {str(ln): t for ln, t in n.items()}
        #: THE STRONG FACTS GO UP TO THE MAP. `file_facts[rel]` is what the
        #: tree pass -- the stage that chooses -- gets to see about a file:
        #: only surprises, at most a few, best (lowest pool rank) first.
        rel = k.split("::", 1)[0]
        if len(file_facts.get(rel, [])) < 3:
            for ln, t in evidence.annotate(root, web, rel, src[k], max_notes=2,
                                           strong_only=True).items():
                fx = f"line {ln}: {t}"
                if fx not in file_facts.setdefault(rel, []) and len(file_facts[rel]) < 3:
                    file_facts[rel].append(fx)
    except Exception:
        pass
json.dump({"ok": True, "rank": d["ranks"][0], "n_pool": len(keys),
           "order": [k for k, _ in head],
           "fold": cpg.fold(full, root),
           "graph": cpg.render(head, root, web, link=link, cap_funcs=KEEP),
           "src": src, "notes": notes, "hot": hot, "file_facts": file_facts,
           "linked": link is not None,
           #: RANKED BY RARITY, NOT ALPHABET. `bridge_prompt` takes the head
           #: of this list, and a sorted() head is the names beginning with
           #: a, b and c -- `allowlist` survives, `quota` and `viewport` are
           #: cut, and the bridge is asked to translate a report using a
           #: menu that does not contain the answer. A name in few files
           #: identifies a component; one in many is plumbing.
           "bridge": {"dead": sorted(dead),
                      "idents": sorted(idents,
                                       key=lambda t: (len({f for f, _ in
                                                           (web.post.get(t) or ())}),
                                                      t))},
           "_want": f'{c["file"]}::{c["qname"]}'},
          open(out, "w"))
open(out + ".log", "w").write(buf.getvalue()[-3000:])
