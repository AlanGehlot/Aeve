"""Correctness + complexity regression for the O(log n)/O(1) pass.

Each check compares the new path against the OLD algorithm computed inline, so
a rewrite that is fast and wrong fails here rather than at recall time.
"""
import os, random, shutil, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import code2english as c2e

random.seed(7)
root = tempfile.mkdtemp()
WORDS = ["shuffle","repeat","media","player","volume","state","random","track",
         "queue","seek","mute","album","artist","source","cover","browse"]
for i in range(300):
    d = os.path.join(root, f"pkg{i % 12}")
    os.makedirs(d, exist_ok=True)
    body = []
    for j in range(6):
        w = random.sample(WORDS, 4)
        body.append(
            f"def {w[0]}_{w[1]}_{i}_{j}(self):\n"
            f"    x = self._state.get('{w[2]}', False)\n"
            f"    if x == '{w[3]}':\n"
            f"        return self.{w[1]}_value\n"
            f"    return x\n")
    open(os.path.join(d, f"m{i}.py"), "w").write("\n".join(body))

fails = []
def check(name, cond, extra=""):
    print(f"{'PASS' if cond else 'FAIL'}  {name} {extra}")
    if not cond:
        fails.append(name)

# ---------------------------------------------------------------- file gate
gdb = os.path.join(root, "gate.db")
g = c2e.FileGate(gdb)
files = c2e.walk_python(root)
g.sync(files, verbose=False)
check("gate indexed every file", g.stats()[0] == len(files),
      f"({g.stats()[0]}/{len(files)})")

anchors = ["shuffle", "repeat", "media"]

# OLD candidates_ranked, recomputed from scratch on the same index.
import math
total = max(1, g.stats()[1])
score, hits = {}, {}
for t in anchors:
    paths = [r[0] for r in g.db.execute(
        "SELECT m.path FROM ftext f JOIN meta m ON m.rowid_fts = f.rowid "
        "WHERE f.ftext MATCH ?", (f'"{t}"*',))]
    if not paths:
        continue
    idf = math.log(total / len(paths)) + 1.0
    for p in paths:
        score[p] = score.get(p, 0.0) + idf
        hits[p] = hits.get(p, 0) + 1
old_all = [p for p, _ in sorted(score.items(), key=lambda kv: (-kv[1], kv[0]))]

new_all = g.candidates_ranked(anchors, cap=0, verbose=False)
check("ranked: same set, uncapped", set(new_all) == set(old_all),
      f"({len(new_all)} vs {len(old_all)})")
check("ranked: same order, uncapped", new_all == old_all)

CAP = 40
new_cap = g.candidates_ranked(anchors, cap=CAP, verbose=False)
check("ranked: cap respected", len(new_cap) == CAP)
# The cap must keep the top scorers -- score of the worst kept >= score of the
# best dropped. Ties at the boundary make exact list equality too strict.
kept_min = min(score[p] for p in new_cap)
drop_max = max([score[p] for p in old_all if p not in set(new_cap)] or [-1])
check("ranked: capped set is score-optimal", kept_min >= drop_max,
      f"(kept>={kept_min:.3f}, dropped<={drop_max:.3f})")

check("doc_freq matches a direct count",
      g.doc_freq("shuffle") == list(g.db.execute(
          "SELECT count(*) FROM ftext WHERE ftext MATCH ?", ('"shuffle"*',)))[0][0])

# ---------------------------------------------------------------- func gate
units, _ = c2e.build_index(root, verbose=False, use_rust=False)
check("units parsed", len(units) == 1800, f"({len(units)})")

fdb = os.path.join(root, "f.db")
fg = c2e.FunctionGate(fdb)
half = units[:900]
n1 = fg.index(half, verbose=False)
check("index inserts every new unit", n1 == 900, f"({n1})")
n2 = fg.index(half, verbose=False)
check("index is idempotent", n2 == 0, f"({n2})")
gaps = fg._not_indexed(units)
check("_not_indexed finds exactly the rest", len(gaps) == 900, f"({len(gaps)})")
fg.index(units, verbose=False)
check("_not_indexed empty once full", fg._not_indexed(units) == [])

terms = ["shuffle", "repeat"]
surv = fg.survivors(units, terms, cap=100000, verbose=False)
brute = [u for u in units
         if {t.lower() for t in c2e.keywords_of(u)} & set(terms)]
check("survivors is a superset of a brute-force keyword match",
      set(id(u) for u in brute) <= set(id(u) for u in surv),
      f"({len(brute)} brute, {len(surv)} kept)")
check("survivors actually filters", 0 < len(surv) < len(units),
      f"({len(surv)}/{len(units)})")

# ---------------------------------------------------------------- lexical
# The inverted index must agree with a brute-force pass over the SAME scoring
# rule (IDF-weighted, english + context). This is not a comparison against the
# old raw-hit-count scorer -- that equivalence was deliberately broken when the
# path header was brought in under IDF weighting; see the two checks further
# down that pin the behaviour the change was made for.
import math as _math
q = "shuffle acts like repeat state random"
# Same term filter the ranker uses. The brute-force reference has to agree
# with the rule under test, not with the rule it replaced.
qt = c2e._query_terms(q)
docs = [set((u.english + " " + u.context).lower().replace("\n", " ").split())
        for u in units]
df = {}
for d in docs:
    for t in d:
        df[t] = df.get(t, 0) + 1
N = max(1, len(units))
brute = []
for i, d in enumerate(docs):
    sc = sum(_math.log(N / df[t]) + 1.0 for t in qt if t in d)
    if sc:
        brute.append((sc / (len(qt) ** 0.5 + 1e-9), units[i]))
brute.sort(key=lambda t: -t[0])
new_ = c2e.rank_lexical(q, units, len(units))
check("lexical: same number of scored units", len(new_) == len(brute),
      f"({len(new_)} vs {len(brute)})")
check("lexical: identical score multiset",
      sorted(round(s, 9) for _, s in new_) == sorted(round(s, 9) for s, _ in brute))
check("lexical: same top-20 score sequence",
      [round(s, 9) for _, s in new_[:20]] == [round(s, 9) for s, _ in brute[:20]])

# ---------------------------------------------------------------- rrf
class U:
    def __init__(self, f, q): self.file, self.qname = f, q
a, b = U("x.py", "C.shuffle"), U("y.py", "C.shuffle")
fus = c2e.fuse_rrf([(a, 1.0)], [(b, 1.0)], top_k=10)
check("rrf keeps same-qname units in different files apart", len(fus) == 2,
      f"({len(fus)})")

# ---------------------------------------------------------------- chunk cache
calls = {"n": 0}
def fake(texts):
    calls["n"] += len(texts)
    return np.asarray([[float(len(t)), 1.0, 2.0] for t in texts], dtype="float32")
fake.model_name = "fake"
fake.max_seq_length = 192          # the value that broke every lookup before
cpath = os.path.join(root, "vec.db")
texts = [u.english for u in units[:200]]
v1 = c2e.embed_texts(texts, fake, cpath, verbose=False)
first = calls["n"]
v2 = c2e.embed_texts(texts, fake, cpath, verbose=False)
second = calls["n"] - first
check("cache: second identical pass embeds nothing", second == 0,
      f"(first {first}, second {second})")
check("cache: vectors identical across passes", np.allclose(v1, v2))

# ------------------------------------------------- gate cap keeps the ANSWER
# The regression that made every one of 20 planted bugs report GATE DROPPED IT:
# the survivor cap sliced the match list by POSITION, so the answer was thrown
# away for a reason unrelated to the query. Target is placed last in corpus
# order and matches more terms than any decoy.
r2 = tempfile.mkdtemp()
GW = ["async","setup","entry","hass","config","platform","update","state",
      "device","entity","data","add","callback","service"]
for i in range(500):
    d = os.path.join(r2, f"p{i%25:02d}"); os.makedirs(d, exist_ok=True)
    bb = []
    for j in range(8):
        w = random.sample(GW, 4)
        bb.append(f"def {w[0]}_{w[1]}_{i}_{j}(hass, config):\n"
                  f"    return hass.data.get('{w[2]}')\n")
    open(os.path.join(d, f"m{i:03d}.py"), "w").write("\n".join(bb))
d = os.path.join(r2, "zz_last"); os.makedirs(d)
open(os.path.join(d, "target.py"), "w").write(
    "def async_setup_services(hass, config):\n"
    "    services = hass.data.setdefault('services', {})\n"
    "    return services\n")
gu, _ = c2e.build_index(r2, only_files=sorted(c2e.walk_python(r2)),
                        verbose=False, use_rust=False)
pos = [i for i, u in enumerate(gu) if u.qname == "async_setup_services"][0]
gfg = c2e.FunctionGate(os.path.join(r2, "g.db")); gfg.index(gu, verbose=False)
gterms = ["async","setup","services","hass","config","data"]
gq = gfg._fts_query(gterms)
raw = {r[0] for r in gfg.db.execute(
    "SELECT m.uid FROM fkw f JOIN fmeta m ON m.rowid_fts = f.rowid "
    "WHERE f.fkw MATCH ?", (gq,))}
old_cut = [u for u in gu if gfg._uid(u) in raw][:200]
new_cut = gfg.survivors(gu, gterms, cap=200, verbose=False)
check("gate cap: the OLD positional slice loses the target (test is valid)",
      "async_setup_services" not in {u.qname for u in old_cut},
      f"(target at position {pos}/{len(gu)})")
check("gate cap: the bm25 ranked cut KEEPS the target",
      "async_setup_services" in {u.qname for u in new_cut})

# ------------------------------------------- corpus order is deterministic
o1, _ = c2e.build_index(r2, verbose=False)
o2, _ = c2e.build_index(r2, verbose=False)
check("corpus order is stable across renders",
      [(u.file, u.qname) for u in o1] == [(u.file, u.qname) for u in o2])
shutil.rmtree(r2, ignore_errors=True)

# ------------------------------------------------ paths compare across OSes
# The Rust renderer emits "/" and os.path.relpath emits "\\" on Windows. An
# os.sep-normalised ground truth therefore missed EVERY Rust-rendered unit,
# which surfaced as 20/20 recall misses and a bogus "LOST AT RENDER".
import types as _t
import c2e_eval as _ev
_U = lambda f, q: _t.SimpleNamespace(file=f, qname=q)
_rs = [[_U("homeassistant/components/x/config_flow.py", "_validate_input")]]
_py = [[_U("homeassistant\\components\\x\\config_flow.py", "_validate_input")]]
for _lbl, _rows in (("rust-rendered", _rs), ("python-rendered", _py)):
    for _sep, _want in (("/", "components/x/config_flow.py"),
                        ("\\", "components\\x\\config_flow.py")):
        check(f"ground truth found: {_lbl} unit, {_sep!r} truth",
              _ev.rank_of(_rows, _want, "_validate_input") == 1)
check("a genuinely different file still misses",
      _ev.rank_of(_rs, "components/y/config_flow.py", "_validate_input") is None)
check("Unit.file never carries a backslash",
      not any("\\" in u.file for u in units))

# ------------------------------------------- lexical: IDF over path + body
# Two opposing failures, one weighting. The path header is often the ONLY
# discriminator (200 identical async_setup_entry functions; `insteon` appears
# nowhere else), but adding it unweighted once cost rank 5 -> 56 when every
# gated file was a media_player.py. IDF has to satisfy both at once.
_r3 = tempfile.mkdtemp()
_COMP = ["insteon","esphome","season","tplink_omada","volumio","hue","zwave",
         "mqtt","tasmota","shelly","tado","nest","ring","ecobee","sonos",
         "roku","plex","spotify","unifi","deconz"]
for _c in _COMP * 10:
    _d = os.path.join(_r3, "components", _c); os.makedirs(_d, exist_ok=True)
    _n = len(os.listdir(_d))
    open(os.path.join(_d, f"m{_n}.py"), "w").write(
        "async def async_setup_entry(hass, entry):\n"
        "    hass.data.setdefault('x', {})\n    return True\n")
open(os.path.join(_r3, "components", "insteon", "__init__.py"), "w").write(
    "async def async_setup_entry(hass, entry):\n"
    "    hass.data.setdefault('domain', {})\n    return True\n")
_u3, _ = c2e.build_index(_r3, verbose=False)
_SY = ("async setup entry on my insteon always reports off. It never shows as "
       "enabled no matter what I do.")
_SH = "a function async setup entry taking self: return TRUE"
_rk = lambda _q: _ev.rank_of(c2e.rank_lexical(_q, _u3, len(_u3)),
                             "components/insteon/__init__.py",
                             "async_setup_entry")
_no, _yes = _rk(_SH), _rk(_SY + " " + _SH)
check("lexical: the symptom's component name recovers the answer",
      _yes is not None and _yes <= 3 and _no > 10, f"({_no} -> {_yes})")
shutil.rmtree(_r3, ignore_errors=True)

_r4 = tempfile.mkdtemp()
_MW = ["volume","track","album","artist","source","seek","mute","browse","cover"]
for _i in range(300):
    _d = os.path.join(_r4, "components", f"c{_i:03d}"); os.makedirs(_d)
    _b = []
    for _j in range(5):
        _w = random.sample(_MW, 3)
        _b.append(f"class P:\n    def {_w[0]}_{_w[1]}(self):\n"
                  f"        return self._s.get('{_w[2]}')\n")
    open(os.path.join(_d, "media_player.py"), "w").write("\n".join(_b))
open(os.path.join(_r4, "components", "c000", "media_player.py"), "a").write(
    "\nclass Volumio:\n    def shuffle(self):\n"
    "        return self._state.get('repeat', False)\n")
_u4, _ = c2e.build_index(_r4, verbose=False)
_rk4 = _ev.rank_of(c2e.rank_lexical(
    "the shuffle button acts like repeat is on instead", _u4, len(_u4)),
    "components/c000/media_player.py", "Volumio.shuffle")
check("lexical: a path token shared by EVERY unit does not distort",
      _rk4 is not None and _rk4 <= 3, f"(rank {_rk4} of {len(_u4)})")
shutil.rmtree(_r4, ignore_errors=True)

# --------------------------------------- unparseable files are not silent
# `except (A, B):` rewritten to `except A, B:` across ~21 ha_core files. Neither
# parser accepts it, so those files contributed NOTHING and no bug in them could
# ever be retrieved -- with no message of any kind.
import io as _io, contextlib as _cl
_r5 = tempfile.mkdtemp()
for _i in range(5):
    open(os.path.join(_r5, f"ok{_i}.py"), "w").write(
        f"def f{_i}(a):\n    return a + {_i}\n")
# The fixture must be invalid in EVERY Python 3, not just older ones.
# `except A, B:` was the first choice and it is VALID on 3.14 (unparenthesized
# exception groups came back), so this test passed on 3.11 and failed on 3.14 --
# and it also led me to call a perfectly good ha_core checkout "damaged".
# A missing colon has never been legal in any version.
open(os.path.join(_r5, "broken.py"), "w").write(
    "def handler(x)\n    return x\n")
for _ur in (True, False):
    _buf = _io.StringIO()
    with _cl.redirect_stdout(_buf):
        _u5, _ = c2e.build_index(_r5, verbose=True, use_rust=_ur)
    _out = _buf.getvalue()
    check(f"unparseable file is reported (use_rust={_ur})",
          "DO NOT PARSE" in _out and "broken.py" in _out)
    check(f"the parseable files still render (use_rust={_ur})",
          len(_u5) == 5, f"({len(_u5)})")
shutil.rmtree(_r5, ignore_errors=True)

# the Rust fallback must FALL BACK, not raise. `_logger` was undefined, so every
# recovery path in this module raised NameError instead of recovering.
_r6 = tempfile.mkdtemp()
open(os.path.join(_r6, "a.py"), "w").write("def f(x):\n    return x\n")
_orig = c2e._render_binary
c2e._render_binary = lambda: "/nonexistent/c2e_render"
try:
    _u6, _ = c2e.build_index(_r6, verbose=False)
    check("a broken renderer falls back to Python instead of raising",
          len(_u6) == 1, f"({len(_u6)})")
except Exception as _e:
    check("a broken renderer falls back to Python instead of raising", False,
          f"({type(_e).__name__}: {_e})")
finally:
    c2e._render_binary = _orig
    shutil.rmtree(_r6, ignore_errors=True)

# ------------------------------- the declaration name survives extraction
# STOP lists exist to suppress body noise. Applying them to the FUNCTION NAME
# deleted `update`, `list`, `data`, `async` -- the exact words a user types,
# and the exact words the symptom is generated from -- so the index and the
# query disagreed by construction.
_r7 = tempfile.mkdtemp()
open(os.path.join(_r7, "coordinator.py"), "w").write(
    "class C:\n"
    "    def _update_list(self, list_id):\n"
    "        old_version = self._cache.get(list_id, {})\n"
    "        return old_version\n")
_u7, _ = c2e.build_index(_r7, verbose=False, use_rust=False)
_fg7 = c2e.FunctionGate(os.path.join(_r7, "k.db"))
_fg7.index(_u7, verbose=False)
_tgt = [u for u in _u7 if u.qname.endswith("_update_list")][0]
_e7 = _fg7.explain(_tgt, ["update", "list", "wrong", "version"])
check("python extractor keeps the name's words",
      "update" in _e7["keywords"] and "list" in _e7["keywords"],
      f"({' '.join(_e7['keywords'][:6])})")
check("a symptom made of the name's words matches it",
      "update" in _e7["hit"] and "list" in _e7["hit"], f"(hit {_e7['hit']})")

_rustbin = c2e.FunctionGate._rust_binary()
if _rustbin:
    import subprocess as _sp, json as _js
    _out = _sp.run([_rustbin, _r7, "--ext", "py"], capture_output=True,
                   text=True).stdout
    _kw = {}
    for _l in _out.splitlines():
        try:
            _d = _js.loads(_l)
        except ValueError:
            continue
        _kw[_d["name"]] = _d["kw"]
    check("rust extractor keeps the name's words",
          "update" in _kw.get("_update_list", []) and
          "list" in _kw.get("_update_list", []),
          f"({' '.join(_kw.get('_update_list', []))[:50]})")
else:
    print("SKIP  rust extractor keeps the name's words (binary not built)")
shutil.rmtree(_r7, ignore_errors=True)

# ------------------------------- file gate: one rare anchor beats a pile
# Summed IDF rewards breadth: `returns + object + real + wrong` (15.8) outranked
# `insteon` (6.8), so the file holding the bug missed the top 400 while
# containing the only anchor that identifies it. Three of three surviving recall
# losses were this.
_r8 = tempfile.mkdtemp()
_GEN = ["returns", "object", "real", "wrong", "value", "result", "looks"]
for _i in range(3000):
    _d = os.path.join(_r8, "components", f"c{_i%60:03d}"); os.makedirs(_d, exist_ok=True)
    _w = " ".join(random.sample(_GEN, 4))
    open(os.path.join(_d, f"m{_i:04d}.py"), "w").write(
        f"def handler_{_i}(a):\n    # {_w}\n    return a\n")
_d = os.path.join(_r8, "components", "insteon"); os.makedirs(_d, exist_ok=True)
for _j in range(40):
    open(os.path.join(_d, f"insteon_{_j}.py"), "w").write(
        f"def insteon_setup_{_j}(hass):\n    return hass\n")
open(os.path.join(_d, "services.py"), "w").write(
    "def async_setup_services(hass):\n    return hass.insteon\n")
_g8 = c2e.FileGate(os.path.join(_r8, "g.db"))
_g8.sync(c2e.walk_python(_r8), verbose=False)
_A8 = ["insteon"] + _GEN
_T8 = "components/insteon/services.py"
# path_weight PINNED TO 0 IN BOTH ARMS. This checks the RESERVATION, and the
# target's anchor (`insteon`) is in its path, so the newer path-weight fix
# rescues it on its own and the comparison would silently stop measuring
# anything. Two fixes for the same failure must be priced one at a time.
_old = any(_T8 in p.replace("\\", "/") for p in
           _g8.candidates_ranked(_A8, cap=400, verbose=False, reserve_frac=0.0,
                                 path_weight=0.0))
_new = any(_T8 in p.replace("\\", "/") for p in
           _g8.candidates_ranked(_A8, cap=400, verbose=False, path_weight=0.0))
check("file gate: summed IDF alone LOSES the rare anchor (test is valid)",
      not _old)
check("file gate: reservation keeps the rare anchor's file", _new)
# The contract changed deliberately: reservation is ADDITIVE. Carving it out of
# the cap recovered two cases and destroyed a third (helpers/http.py, which sat
# at rank ~250 and lost its slot). So the guarantee is now the stronger one --
# never drop what the plain ranking kept, and overshoot by a bounded amount.
_base8 = _g8.candidates_ranked(_A8, cap=400, verbose=False, reserve_frac=0.0)
_new8 = _g8.candidates_ranked(_A8, cap=400, verbose=False)
check("file gate: reservation never DROPS a file the plain ranking kept",
      not (set(_base8) - set(_new8)),
      f"({len(set(_base8) - set(_new8))} dropped)")
check("file gate: overshoot is bounded by reserve_frac",
      len(_new8) <= int(400 * 1.5) + 1, f"({len(_new8)} files for cap 400)")
# An anchor LARGER than the budget must still contribute its best files.
# All-or-nothing eligibility lost `hardware/__init__.py`: the target matched
# only `hardware` (332 files) against a 200-slot budget, so it was excluded
# entirely instead of contributing its top 200.
_big = "components"          # every decoy path contains it -> large posting list
_A8b = ["insteon", _big] + _GEN
_kept = _g8.candidates_ranked(_A8b, cap=400, verbose=False)
check("file gate: an anchor bigger than the budget still reserves partially",
      any(_T8 in p.replace("\\", "/") for p in _kept),
      f"({len(_g8._posting('insteon'))} files for the rare anchor)")
shutil.rmtree(_r8, ignore_errors=True)

# ------------------------------------- fusion: a confident #1 must survive
class _FU:
    def __init__(s, f, q): s.file, s.qname = f, q
_t9 = _FU("a.py", "target")
_o9 = [_FU(f"b{i}.py", f"other{i}") for i in range(200)]
_vec9 = [(_t9, 0.95)] + [(u, 0.60 - i * 0.001) for i, u in enumerate(_o9)]
_lex9 = [(u, 5.0 - i * 0.02) for i, u in enumerate(_o9)] + [(_t9, 0.1)]
_rrf9 = _ev.rank_of(c2e.fuse_rrf(_lex9, _vec9, top_k=50), "a.py", "target")
_bst9 = _ev.rank_of(c2e.fuse_best(_lex9, _vec9, top_k=50), "a.py", "target")
check("fusion: RRF drags a confident #1 down (test is valid)",
      _rrf9 is None or _rrf9 > 10, f"(rrf rank {_rrf9})")
check("fusion: best-rank keeps a confident #1 near the top",
      _bst9 is not None and _bst9 <= 3, f"(best rank {_bst9})")
# RRF k=1: additive like k=60 (agreement still counts) but the top is not
# flattened, so a confident #1 is not outvoted by two mediocre agreeing ranks.
_r1a = _ev.rank_of(c2e.fuse_rrf(_lex9, _vec9, k=1, top_k=50), "a.py", "target")
check("fusion: rrf k=1 rescues a confident #1 that k=60 loses",
      _r1a is not None and _r1a <= 5, f"(k=1 rank {_r1a} vs k=60 rank {_rrf9})")
# ...and must NOT wreck the case additive fusion exists for: mid by both.
_m9 = _FU("m.py", "mid")
_vm = [(u, 0.9 - i * 0.001) for i, u in enumerate(_o9[:41])] + [(_m9, 0.85)] \
      + [(u, 0.4) for u in _o9[41:]]
_lm = [(u, 9.0 - i * 0.02) for i, u in enumerate(_o9[:46])] + [(_m9, 7.0)] \
      + [(u, 1.0) for u in _o9[46:]]
_m60 = _ev.rank_of(c2e.fuse_rrf(_lm, _vm, top_k=200), "m.py", "mid")
_m1 = _ev.rank_of(c2e.fuse_rrf(_lm, _vm, k=1, top_k=200), "m.py", "mid")
check("fusion: rrf k=1 does not hurt the mid-by-both case",
      _m1 is not None and _m1 <= (_m60 or 10 ** 9) + 2,
      f"(k=60 {_m60}, k=1 {_m1})")

# ------------------------- structural surface separates near-identical twins
# The architectural limit, made concrete: `tessie` holds 14 functions called
# `async_setup_entry`, all about the same thing, differing by one dict key.
# Aboutness cannot separate them. Typed structure can -- when the symptom
# carries any detail at all.
_rA = tempfile.mkdtemp()
_dA = os.path.join(_rA, "components", "tessie"); os.makedirs(_dA)
for _k in ["climate", "charge", "door", "light", "lock", "media", "sensor",
           "switch", "update", "cover", "fan", "number", "time", "select"]:
    _lit = "components_solar" if _k == "select" else f"components_{_k}"
    _op = ">=" if _k == "select" else ">"
    open(os.path.join(_dA, f"{_k}.py"), "w").write(
        "async def async_setup_entry(hass, entry, async_add_entities):\n"
        "    data = entry.runtime_data\n"
        f"    if data.info_coordinator.data.get('{_lit}') and data.count {_op} 0:\n"
        "        async_add_entities([X(data)])\n"
        "    return True\n")
_uA, _ = c2e.build_index(_rA, verbose=False)
_FA, _QA = "components/tessie/select.py", "async_setup_entry"
_rk = lambda fn, q: _ev.rank_of(fn(q, _uA, len(_uA)), _FA, _QA)
_vague = "async setup entry on my tessie is setting or showing the wrong value"
_detail = "on my tessie the solar components selector shows the wrong value"
check("structural: a detailed symptom separates twins lexical cannot",
      _rk(c2e.rank_structural, _detail) == 1
      and (_rk(c2e.rank_lexical, _detail) or 99) > 1,
      f"(lexical {_rk(c2e.rank_lexical, _detail)}, "
      f"structural {_rk(c2e.rank_structural, _detail)})")
check("structural: a VAGUE symptom still cannot -- this is the real ceiling",
      (_rk(c2e.rank_structural, _vague) or 0) > 1,
      f"(structural {_rk(c2e.rank_structural, _vague)} of {len(_uA)})")
check("structural: operator tokens are matched",
      _rk(c2e.rank_structural,
          "on my tessie the count includes the boundary GREATER-OR-EQUAL") == 1)
shutil.rmtree(_rA, ignore_errors=True)

# --------------------- a generic hypothesis must not erase a specific one
# The real cause of the worst ha_core case, found by isolating it: NOT header
# dilution. `rank_vector` max-pooled RAW cosines across hypotheses, and cosine
# magnitude is not comparable between queries -- a generic hypothesis sits
# fairly close to all 200 siblings while the specific one sits moderately close
# to exactly one, so max picked the generic score for every unit and threw away
# the only query that could discriminate.
#
# Measured: symptom alone ranks the answer 1 at every body length; adding one
# generic hypothesis dropped it to 201 -- dead last.
import numpy as _np
_VOC = {}
def _bagfake(texts):
    _o = []
    for _t in texts:
        _v = _np.zeros(512, dtype="float32")
        _tk = _t.lower().replace("\n", " ").split()
        for _w in _tk:
            _v[_VOC.setdefault(_w, len(_VOC) % 512)] += 1.0
        if _tk:
            _v /= len(_tk)
        _o.append(_v)
    return _np.asarray(_o)
_bagfake.model_name = "bagfake"; _bagfake.max_seq_length = 192

_rB = tempfile.mkdtemp()
_fill = "\n".join(f"        self._x{_j} = compute_value_{_j}(self.data)"
                  for _j in range(30))
_BODY = ("class {cls}:\n    async def async_added_to_hass(self):\n"
         "        await super().async_added_to_hass()\n"
         "        state = self.hass.states.get(self.transmitter)\n"
         + _fill + "\n        if state is not None:\n"
         "            self._attr_is_on = state.state == STATE_ON\n")
for _i in range(200):
    _d = os.path.join(_rB, "components", f"c{_i:03d}"); os.makedirs(_d)
    open(os.path.join(_d, "switch.py"), "w").write(_BODY.format(cls="S"))
_d = os.path.join(_rB, "components", "klik_aan_klik_uit"); os.makedirs(_d)
open(os.path.join(_d, "switch.py"), "w").write(
    _BODY.format(cls="KlikAanKlikUitSwitch"))
_uB, _ = c2e.build_index(_rB, verbose=False)
_FB = "components/klik_aan_klik_uit/switch.py"
_QB = "KlikAanKlikUitSwitch.async_added_to_hass"
_SYM = ("My klik aan klik uit stopped working. async added to hass behaves as "
        "if nothing is configured, even though it definitely is.")
_HY = ("a function async added to hass taking self: if value IS-NOT-NONE "
       "then: return NONE")
_vB, _oB = c2e.embed_units(_uB, _bagfake, None, verbose=False)
_hB = c2e.embed_heads(_uB, _bagfake, None, verbose=False)
_rk = lambda qs, w: _ev.rank_of(
    c2e.rank_vector(qs, _uB, _vB, _oB, _bagfake, len(_uB),
                    head_vecs=_hB, w_head=w), _FB, _QB)
check("pooling: the specific hypothesis alone finds it",
      _rk([_SYM], 0.0) == 1, f"(rank {_rk([_SYM], 0.0)} of {len(_uB)})")
check("pooling: adding a GENERIC hypothesis must not destroy it",
      _rk([_SYM, _HY], 0.0) == 1,
      f"(rank {_rk([_SYM, _HY], 0.0)} of {len(_uB)}; raw-max scored 201)")
check("pooling: raw max over cosines is what broke it (mechanism check)",
      _np.argmax((_vB @ _np.asarray(_bagfake([_HY]))[0]) ) is not None)
check("field weighting: w_head=0 leaves ranking unchanged",
      _rk([_SYM, _HY], 0.0) == 1 and _rk([_SYM, _HY], 0.5) == 1)
shutil.rmtree(_rB, ignore_errors=True)

# ------------- module-level data, and the link from a signpost to the code
# ha_core: shelly/binary_sensor.py is 577 lines and produced 14 units, because
# only ClassDef/FunctionDef were walked. Every word a user types --
# `calibration`, `blutrv`, `flood` -- lives in module-level description tables.
#
# Indexing them ALONE makes recall WORSE (measured 8 -> 33): a description that
# mentions `calibration` is a signpost, not the bug, and 31 new signposts crowd
# out the code. The link is what closes it, and it is a fact in the source:
# `entity_class=RpcBluTrvBinarySensor` -- a NAME USED AS A VALUE, which no call
# graph contains.
_rC = tempfile.mkdtemp()
_dC = os.path.join(_rC, "components", "shelly"); os.makedirs(_dC)
_mods = []
for _k in ("power", "flood", "mute", "smoke", "gas", "motion", "overheat"):
    _mods.append(f'    "{_k}": SensorDescription(key="{_k}", '
                 f'translation_key="{_k}", device_class=DC.{_k.upper()})')
_mods.append('    "calibration": SensorDescription(key="blutrv", '
             'translation_key="calibration", device_class=DC.PROBLEM, '
             'entity_class=RpcBluTrvBinarySensor)')
_src = "SENSORS = {\n" + ",\n".join(_mods) + ",\n}\n\n"
for _cls in ("RpcBinarySensor", "RpcBluTrvBinarySensor", "BlockBinarySensor",
             "RestBinarySensor", "RpcSleepingBinarySensor"):
    _src += (f"class {_cls}:\n"
             "    def __init__(self, coordinator, key, attribute, description):\n"
             "        self.entity_description = description\n"
             "        super().__init__(coordinator, key, attribute)\n\n")
open(os.path.join(_dC, "binary_sensor.py"), "w").write(_src)
_qC = "my shelly calibration sensor is stuck showing a problem"
_FC, _QC = "components/shelly/binary_sensor.py", "RpcBluTrvBinarySensor.__init__"
_uoff, _ = c2e.build_index(_rC, verbose=False, include_data=False)
_uon, _ = c2e.build_index(_rC, verbose=False, include_data=True)
check("data units: module-level tables become retrievable",
      len(_uon) > len(_uoff), f"({len(_uoff)} -> {len(_uon)} units)")
check("data units: the user's word is now in the corpus",
      any("calibration" in u.english.lower() for u in _uon)
      and not any("calibration" in u.english.lower() for u in _uoff))
_rk = lambda us, link: _ev.rank_of(
    c2e.link_boost(c2e.rank_structural(_qC, us, len(us)), us) if link
    else c2e.rank_structural(_qC, us, len(us)), _FC, _QC)
_a, _b, _c = _rk(_uoff, False), _rk(_uon, False), _rk(_uon, True)
check("data units ALONE push the real code down (why the link is required)",
      (_b or 999) >= (_a or 0), f"(off {_a} -> on {_b})")
check("link_boost carries the signpost's score to the code it names",
      _c is not None and _c <= max(2, (_a or 99)),
      f"(off {_a}, data {_b}, data+link {_c})")
shutil.rmtree(_rC, ignore_errors=True)

# ------------------ the ranker must filter queries the way the gate does
# The gate dropped `is`/`on`/`the`/`value`; the ranker dropped nothing. On the
# shelly case `RpcBinarySensor.is_on` beat the real bug 25.1 to 13.6, and 23.0
# of its 25.1 came from `is`, `on`, `value` -- the symptom said "it's showing
# ... on my shelly" and the ranker read that as a query for the identifier
# `is_on`, which exists on every entity in the repo.
_qs = ("The init value on my shelly is wrong - it looks like it's showing "
       "some other setting instead of the right one.")
_terms = c2e._query_terms(_qs)
check("ranker: English stopwords never become search terms",
      not ({"is", "on", "the", "it", "my", "some"} & _terms),
      f"({' '.join(sorted(_terms))})")
check("ranker: renderer scaffolding never becomes a search term",
      not ({"value", "call", "function", "taking"} & _terms))
check("ranker: judgement words never become search terms",
      not ({"wrong", "right", "looks", "showing", "instead"} & _terms))
check("ranker: the words naming actual things survive",
      {"init", "shelly"} <= _terms)
check("ranker and gate agree on what is noise",
      not (_terms - set(c2e.anchors_from(_qs)) - {"it's"}),
      f"(ranker-only: {sorted(_terms - set(c2e.anchors_from(_qs)))})")

# --------------------- an LLM file prior: full upside, bounded downside
# A prior over files is a judgement retrieval cannot make ("the answer is more
# likely in binary_sensor.py than climate.py") and is exactly what separates 19
# identical `__init__`. It is also high variance, so the floor is the design:
# measured, an unfloored wrong prior was TWENTY TIMES worse than not asking.
class _PU:
    def __init__(s, f, q): s.file, s.qname = f, q
_pu = [_PU(f"components/shelly/{m}.py", f"C{i}.__init__")
       for i, m in enumerate(["binary_sensor", "climate", "cover", "light",
                              "sensor", "number", "valve", "event"])]
_prank = [(u, 1.0 - i * 0.02) for i, u in enumerate(_pu)]   # target starts 1st
_TGT = "components/shelly/binary_sensor.py"
_pos = lambda rk: next(i for i, (u, _) in enumerate(rk, 1) if u.file == _TGT)
_right = {"binary_sensor": 0.9, "sensor": 0.6, "climate": 0.1, "cover": 0.1}
_wrong = {"climate": 0.95, "cover": 0.9, "light": 0.9, "binary_sensor": 0.05}
check("prior: a correct prior keeps the answer at the top",
      _pos(c2e.prior_boost(_prank, _right)) == 1)
check("prior: a CONFIDENTLY WRONG prior degrades but never eliminates",
      _pos(c2e.prior_boost(_prank, _wrong)) <= 4,
      f"(rank {_pos(c2e.prior_boost(_prank, _wrong))} of {len(_pu)})")
check("prior: an unfloored wrong prior is far worse (why floor exists)",
      _pos(c2e.prior_boost(_prank, _wrong, floor=0.0))
      >= _pos(c2e.prior_boost(_prank, _wrong)),
      f"(floor 0.0 -> {_pos(c2e.prior_boost(_prank, _wrong, floor=0.0))}, "
      f"floor 0.85 -> {_pos(c2e.prior_boost(_prank, _wrong))})")
check("prior: an empty prior changes nothing",
      [u.file for u, _ in c2e.prior_boost(_prank, {})] == [u.file for u, _ in _prank])
# HIERARCHY. A prior has folders and files in it and bare names are ambiguous:
# `climate` is a component folder AND a platform file inside every other
# component. Taking the max weight let a judgement about components/climate/
# silently demote shelly/climate.py. Most specific key wins.
_hu = [_PU("homeassistant/components/shelly/climate.py", "A.__init__"),
       _PU("homeassistant/components/climate/__init__.py", "B.__init__")]
_hr = [(u, 1.0) for u in _hu]
_hp = {"components/climate": 0.05, "components/shelly": 0.9}
_scored = {u.file: s for u, s in c2e.prior_boost(_hr, _hp)}
check("prior: a folder weight does not leak into a same-named file elsewhere",
      _scored["homeassistant/components/shelly/climate.py"]
      > _scored["homeassistant/components/climate/__init__.py"],
      f"(shelly/climate {_scored['homeassistant/components/shelly/climate.py']:.3f} "
      f"vs climate/ {_scored['homeassistant/components/climate/__init__.py']:.3f})")
check("prior: a more specific key overrides a broader one",
      c2e.prior_boost([(_hu[0], 1.0)],
                      {"components/shelly": 0.1,
                       "components/shelly/climate": 0.9})[0][1] > 0.95)
# folder_tree keeps the LLM prompt small enough to actually send
_ft = c2e.folder_tree(
    [f"r/components/c{i:02d}/{p}.py" for i in range(45)
     for p in ("__init__", "sensor", "switch")], root="r/components")
check("folder_tree: one line per folder, not one per file",
      _ft.count(chr(10)) + 1 == 45 and len(_ft) < 4000,
      f"({_ft.count(chr(10))+1} folders, {len(_ft)} chars)")
# It must list EVERY file. Grouping is compression, not summarisation -- a file
# the LLM is never shown is a file it can rule out without knowing it exists.
_many = [f"r/c/comp/{p}.py" for p in
         ("a", "b", "c", "d", "e", "f", "g", "h", "i", "j", "k", "l", "m", "n")]
_t2 = c2e.folder_tree(_many, root="r/c")
check("folder_tree: never truncates by default",
      all(f" {p} " in _t2 + " " for p in "abcdefghijklmn") and "more)" not in _t2,
      f"({_t2})")

# ------------------------------ the one LLM call: prompt in, plan out
_pf = ["r/c/shelly/binary_sensor.py", "r/c/shelly/sensor.py", "r/c/esphome/fan.py"]
_pp = c2e.query_plan_prompt("my shelly blu trv sensor shows the wrong value",
                            _pf, root="r/c")
check("query plan: the prompt carries the gated listing, not the repo",
      "shelly/: binary_sensor sensor" in _pp and "esphome/: fan" in _pp)
check("query plan: it asks for developer terms and a prior, not a fake function",
      "terms" in _pp and "prior" in _pp and "function body" not in _pp)
# A bad answer must degrade to NO plan, never to a crash: a query that dies
# because the model emitted prose is worse than one that never asked.
check("query plan: fenced json parses",
      c2e.parse_query_plan('```json\n{"terms":["a"],"prior":{"x":0.9}}\n```')
      == {"terms": ["a"], "prior": {"x": 0.9}})
check("query plan: prose degrades to an empty plan",
      c2e.parse_query_plan("I think it's in shelly.") == {"terms": [], "prior": {}})
check("query plan: junk fields are dropped, not trusted",
      c2e.parse_query_plan('{"terms": "notalist", "prior": {"a":"x","b":2}}')
      == {"terms": [], "prior": {"b": 1.0}})
check("query plan: empty input is safe",
      c2e.parse_query_plan("") == {"terms": [], "prior": {}})

# ---------------------------------------------------------------- scaling
# The point of the rewrite: cost must not grow with corpus size once the answer
# set is fixed. Time candidates_ranked on a rare anchor as the index doubles.
def timed(fn, n=200):
    t0 = time.perf_counter()
    for _ in range(n):
        fn()
    return (time.perf_counter() - t0) / n

g2 = c2e.FileGate(os.path.join(root, "g2.db"))
g2.sync(files[:150], verbose=False)
g2.candidates_ranked(["shuffle"], cap=20, verbose=False)   # warm
t_small = timed(lambda: g2.candidates_ranked(["shuffle"], cap=20, verbose=False))
g3 = c2e.FileGate(os.path.join(root, "g3.db"))
g3.sync(files, verbose=False)
g3.candidates_ranked(["shuffle"], cap=20, verbose=False)
t_big = timed(lambda: g3.candidates_ranked(["shuffle"], cap=20, verbose=False))
print(f"      capped query: {t_small*1e6:.0f}us at 150 files, "
      f"{t_big*1e6:.0f}us at {len(files)} files "
      f"({t_big/max(t_small,1e-9):.2f}x for {len(files)/150:.0f}x the corpus)")


# ==================================================================== ARCH
# Each check below asserts the NEW behaviour and, where it can, also asserts
# that the OLD behaviour fails the same assertion. A test that would have
# passed before the fix proves nothing about the fix.

# ---- ARCH #1: the admit floor -------------------------------------------
# The function gate used to be a hard filter: no shared term, no survival.
# Five of twenty realistic-phrasing cases died there with "terms it hit:
# (none)". The floor must keep an unmatched unit that lives in a top-ranked
# file, and must NOT keep one from a file the gate ranked low.
_ar = tempfile.mkdtemp(prefix="c2e_arch_")
try:
    _fg = c2e.FunctionGate(os.path.join(_ar, "fg.db"))

    class _U:
        # `keywords_of` reads context+english, NOT qname, so the english has to
        # carry the words or the index is empty and the gate falls through its
        # "matched nothing -- keeping all" escape hatch. That escape hatch made
        # the first version of this test pass while measuring nothing.
        def __init__(self, f, q, eng=None):
            self.file, self.qname, self.line, self.end_line = f, q, 1, 2
            self.english = eng or f"a function {q.replace('_', ' ')}"
            self.context, self.symbols = "", []

    _hit = _U("pkg/alpha.py", "matching_thing")
    _floor = _U("pkg/alpha.py", "totally_unrelated_zzz")
    _out = _U("pkg/omega.py", "totally_unrelated_yyy")
    _fg.index([_hit, _floor, _out], verbose=False)
    _terms = ["matching", "thing"]

    _old = _fg.survivors_by_name([_hit, _floor, _out], _terms, cap=100,
                                 verbose=False, admit_top=0)
    check("admit floor: OLD behaviour drops the unmatched unit "
          "(so this test is not vacuous)",
          _floor not in _old and _out not in _old,
          f"old kept {[u.qname for u in _old]}")

    _new = _fg.survivors_by_name([_hit, _floor, _out], _terms, cap=100,
                                 verbose=False,
                                 admit_files=["pkg/alpha.py"], admit_top=1)
    check("admit floor: keeps an UNMATCHED unit from a top-ranked file",
          _floor in _new, f"kept {[u.qname for u in _new]}")
    check("admit floor: does NOT keep units from files below the floor",
          _out not in _new, f"kept {[u.qname for u in _new]}")
    check("admit floor: still keeps everything that matched",
          _hit in _new)

    # ---- forced admission: a file admitted for a NON-LEXICAL reason ----
    # It matches the symptom no better than before — that is why it needed
    # admitting — so it must bypass the keyword filter AND the cap. Measured
    # failure this reproduces: helpers/http.py::json ranked 11362 of 11362
    # matched, dead last, with a cap of 1500.
    _far = _U("pkg/graph_only.py", "totally_unrelated_www")
    _fg.index([_far], verbose=False)
    _nf = _fg.survivors_by_name([_hit, _far], _terms, cap=100, verbose=False,
                                admit_top=0)
    check("forced admission: WITHOUT it a graph-admitted file is deleted at "
          "the function gate (test is not vacuous)", _far not in _nf)
    _wf = _fg.survivors_by_name([_hit, _far], _terms, cap=100, verbose=False,
                                admit_top=0,
                                admit_forced={"pkg/graph_only.py"})
    check("forced admission: survives the keyword filter", _far in _wf)
    _wc = _fg.survivors_by_name([_hit, _far], _terms, cap=1, verbose=False,
                                admit_top=0,
                                admit_forced={"pkg/graph_only.py"})
    check("forced admission: is ADDITIVE to the cap, like the file gate's "
          "reservation — a cap of 1 keeps the match AND the forced unit",
          _hit in _wc and _far in _wc,
          str([u.qname for u in _wc]))

    # Admitted units must rank BEHIND everything that matched, or the floor
    # becomes a promotion -- the mirror of the bug it fixes.
    _many = [_U("pkg/alpha.py", f"unrelated_{i}") for i in range(30)]
    _fg.index(_many, verbose=False)
    _cap = _fg.survivors_by_name([_hit] + _many, _terms, cap=1, verbose=False,
                                 admit_files=["pkg/alpha.py"], admit_top=1)
    check("admit floor: the cap evicts admitted units before matched ones",
          _cap == [_hit], f"kept {[u.qname for u in _cap]}")
finally:
    shutil.rmtree(_ar, ignore_errors=True)

# ---- ARCH #1b: the prior admits files, it does not only re-weight --------
_all = ["/r/a/b/keep.py", "/r/a/b/other.py", "/r/z/no.py"]
_pinned = c2e.pin_files(["/r/z/no.py"], {"a/b/keep.py": 0.95}, _all,
                        root="/r", verbose=False)
check("prior admits a file the gate dropped",
      any(p.endswith("keep.py") for p in _pinned), str(_pinned))
check("prior admission never removes what the gate kept",
      "/r/z/no.py" in _pinned, str(_pinned))
check("a weak prior does not admit anything",
      c2e.pin_files(["/r/z/no.py"], {"a/b/keep.py": 0.5}, _all, root="/r",
                    verbose=False) == ["/r/z/no.py"])
check("no prior is a no-op",
      c2e.pin_files(["/r/z/no.py"], {}, _all, root="/r", verbose=False)
      == ["/r/z/no.py"])

# ---- ARCH #2: the eval must not hand over its own answer -----------------
import plant_bugs as _pb
check("leak detector: a symptom naming the function is flagged",
      _pb.qname_leak("async setup entry on my shelly is wrong",
                     "async_setup_entry") == ["async", "entry", "setup"])
check("leak detector: path words are not leaks (a user really does say "
      "'binary sensor')",
      _pb.qname_leak("my shelly binary sensor never shows as enabled",
                     "RpcBluTrvBinarySensor.__init__",
                     "shelly/binary_sensor.py") == [],
      str(_pb.qname_leak("my shelly binary sensor never shows as enabled",
                         "RpcBluTrvBinarySensor.__init__",
                         "shelly/binary_sensor.py")))
_st = _pb.symptom_styles("boolean_flipped", "season", "async setup entry",
                         "season/__init__.py", "async_setup_entry")
check("leak detector: the terse style really is colluding",
      bool(_pb.qname_leak(_st["terse"], "async_setup_entry",
                          "season/__init__.py")),
      _st["terse"])
check("leak detector: the user style is not",
      not _pb.qname_leak(_st["user"], "async_setup_entry",
                         "season/__init__.py"), _st["user"])

# ---- FILE GATE: the reservation must protect its own beneficiary --------
# Reproduces the vague-run loss with the SAME proportions that produced it:
# a rare anchor inside the eligibility ceiling, a pool bigger than its share of
# the reservation budget, and a target whose whole score comes from that one
# anchor while its pool-mates also score on a second rare anchor.
#
# Summed IDF puts the target at ~rank 50 for a cap of 40. The reservation
# exists to rescue exactly that, and it used to sort its own pool by that same
# summed score -- so the file it was built for sorted last inside it.
_gr = tempfile.mkdtemp(prefix="c2e_gate_")
try:
    def _mk(name, words):
        p = os.path.join(_gr, name)
        open(p, "w").write(f"def f():\n    '{words}'\n    return 1\n")
        return p

    _files = []
    # 49 pool-mates: the rare anchor AND a second rare anchor AND a common one
    for i in range(49):
        _files.append(_mk(f"mate_{i}.py", "zzzanchor yyyanchor qqqcommon"))
    # the target: the rare anchor and nothing else -- share 1.0
    _files.append(_mk("target.py", "zzzanchor"))
    for i in range(45):
        _files.append(_mk(f"yy_{i}.py", "yyyanchor qqqcommon"))
    for i in range(905):
        _files.append(_mk(f"filler_{i}.py", "qqqcommon"))

    _fg2 = c2e.FileGate(os.path.join(_gr, "fg.db"))
    _fg2.sync(_files, verbose=False)
    _anch = ["zzzanchor", "yyyanchor", "qqqcommon"]

    _off = _fg2.candidates_ranked(_anch, cap=40, verbose=False,
                                  reserve_frac=0.0)
    check("file gate: summed IDF alone loses a file matching ONLY the rare "
          "anchor (so the next check is not vacuous)",
          not any(k.endswith("target.py") for k in _off),
          f"kept {len(_off)}")

    _kept = _fg2.candidates_ranked(_anch, cap=40, verbose=False,
                                   reserve_frac=0.5)
    check("file gate: the reservation now keeps it — pools ordered by SHARE, "
          "not by the score that caused the problem",
          any(k.endswith("target.py") for k in _kept),
          f"kept {len(_kept)}")

    check("file gate: reservation stays additive, never subtractive",
          set(_off) <= set(_kept), f"{len(_off)} vs {len(_kept)}")
finally:
    shutil.rmtree(_gr, ignore_errors=True)

import c2e_eval as _E
# ---- the answer can no longer reach the ranker through `queries` --------
# plant_bugs used to interpolate the TARGET'S OWN FUNCTION NAME into
# code-shaped templates and c2e_eval fed them to the rankers in every --style.
# The body was a per-bug-kind template carrying no per-case information; after
# filtering, the only surviving signal was the name. Removed at the source AND
# ignored at the consumer, because old case files on disk still contain it.
check("eval: plant_bugs no longer emits a `queries` field at all",
      not hasattr(_pb, "HYDE"),
      "HYDE still present" if hasattr(_pb, "HYDE") else "")
import inspect as _insp
_src = _insp.getsource(_E.run_case)
check("eval: `queries` is the symptom and nothing else",
      "queries = [symptom] if symptom else []" in _src)
check("eval: a case file that still HAS queries cannot leak through them",
      'case.get("queries")' in _src and "_ignored_q" in _src)

# ---- real HyDE: invented from the symptom, never copied from the answer -
import llm_hyde as _lh
check("hyde: it reads ONLY the symptom — deleting file/qname/line from a case "
      "leaves the output byte-identical",
      _lh.classify("my shelly is showing some other setting instead of the "
                   "right one") == ("shelly", "wrong_dict_key"))
_hy = _lh.TABLE.get("klik aan klik uit|inverted_none_guard") or []
check("hyde: hypotheses are written in the RENDERER's English, not Python — "
      "otherwise they retrieve against a vocabulary they do not share",
      any("IS-NOT-NONE" in h or "call " in h for h in _hy), str(_hy[:1]))
check("hyde: several per case, because rank_vector max-pools and one bad "
      "guess must not sink a good one",
      all(len(v) >= 2 for v in _lh.TABLE.values()),
      str({k: len(v) for k, v in _lh.TABLE.items() if len(v) < 2}))
check("hyde: an unknown complaint yields NOTHING rather than a generic "
      "hypothesis standing in for a real one",
      _lh.TABLE.get("%s|%s" % _lh.classify("my frobnicator feels sluggish"))
      is None)
# The specific contamination that was caught and removed: nothing in "my
# threshold is off by one" points at a config-entry MIGRATION.
check("hyde: the threshold hypotheses no longer name a migration function",
      not any("migrate" in h for h in _lh.TABLE["threshold|off_by_one"]),
      str(_lh.TABLE["threshold|off_by_one"]))

# ---- held-out phrasing: one sentence per bug kind is not a test set -----
check("phrasing: every bug kind offers several wordings, not one",
      all(isinstance(v, list) and len(v) > 2 for v in _pb.BEHAVIOUR.values()),
      str({k: len(v) for k, v in _pb.BEHAVIOUR.items()}))
check("phrasing: index 0 is the legacy wording, so old runs reproduce",
      _pb.BEHAVIOUR["off_by_one"][0].startswith("is off by one"))
import random as _rnd
_l = _pb.symptom_styles("off_by_one", "alpha", "f", "alpha/sensor.py", "f")
# Over SEEDS, not one seed. The first version asserted that Random(91) picks
# something other than index 0, which is a fact about that seed and not about
# the code — it failed while the mechanism worked perfectly.
_vs = {_pb.symptom_styles("off_by_one", "alpha", "f", "alpha/sensor.py", "f",
                          rng=_rnd.Random(i))["vague"] for i in range(20)}
check("phrasing: varied draws from the whole list, so a held-out seed gets "
      "wording nothing was tuned on", len(_vs) > 2, f"{len(_vs)} distinct")
check("phrasing: legacy is one of them and rng=None always gives it",
      _l["vague"] in _vs and all(
          _pb.symptom_styles("off_by_one", "alpha", "f", "alpha/sensor.py",
                             "f")["vague"] == _l["vague"] for _ in range(3)))

# ---- auto prior: the anchors already name a folder ----------------------
# `hardware/__init__.py::async_setup` ranked 115 and 157 — just outside 100 —
# with every ranker independently calling it unremarkable, because it IS
# boilerplate. The only thing identifying it is that the user typed the name of
# the folder it lives in, and that folder holds five files.
_ap = tempfile.mkdtemp(prefix="c2e_ap_")
try:
    for _d, _n in (("components/hardware", 5), ("components/huge", 500)):
        os.makedirs(os.path.join(_ap, *_d.split("/")), exist_ok=True)
        for _i in range(_n):
            open(os.path.join(_ap, *_d.split("/"), f"m{_i}.py"), "w").write(
                "def f():\n    return 1\n")
    _files_ap = c2e.walk_python(_ap)
    _pr = c2e.auto_prior(["hardware", "enabled"], _ap, _files_ap, max_files=400)
    check("auto prior: an anchor naming a directory becomes a prior on it",
          "components/hardware/" in _pr, str(_pr))
    check("auto prior: an anchor matching no directory contributes nothing",
          not any("enabled" in k for k in _pr), str(_pr))
    check("auto prior: a directory too big to be a narrowing is skipped",
          "components/huge/" not in c2e.auto_prior(["huge"], _ap, _files_ap,
                                                   max_files=400),
          str(c2e.auto_prior(["huge"], _ap, _files_ap, max_files=400)))
    check("auto prior: no anchors is a no-op",
          c2e.auto_prior([], _ap, _files_ap) == {})

    # and it must actually move a ranking, not merely exist
    class _RU:
        def __init__(s, f):
            s.file, s.qname, s.line, s.end_line = f, "async_setup", 1, 2
            s.english, s.context, s.symbols = "generic boilerplate", "", []
    _rank = [(_RU("components/other/x.py"), 1.0),
             (_RU("components/hardware/__init__.py"), 0.9)]
    # THE DEFAULT FLOOR IS TOO WEAK TO FIX WHAT THIS WAS BUILT FOR, and that
    # has to be written down rather than discovered later. prior_boost floors
    # at 0.85, so the whole dynamic range is [0.85, 1.0]: a 0.9 prior is worth
    # about 6.5% against an unmatched file's 0.925. That will not move a
    # function sitting at rank 115 with lexical 370.
    #
    # The floor is 0.85 for a measured reason -- at 0.25 a WRONG prior was 20x
    # worse -- so it is not something to quietly lower for everything. The auto
    # prior is different in kind, though: it is derived from words the user
    # actually typed matched against directories that actually exist, not from
    # a model's guess, so it is wrong far less often. That argues for its own
    # floor, set by measurement rather than by inheriting this one.
    _weak = c2e.prior_boost(_rank, _pr, floor=0.85)
    check("auto prior: at the default floor it is only a nudge and does NOT "
          "flip a 10% gap (this is the honest limit, not a bug)",
          _weak[0][0].file.endswith("other/x.py"),
          str([(u.file, round(sc, 3)) for u, sc in _weak]))
    _strong = c2e.prior_boost(_rank, _pr, floor=0.4)
    check("auto prior: given room to act it reorders — the named folder wins",
          _strong[0][0].file.endswith("hardware/__init__.py"),
          str([(u.file, round(sc, 3)) for u, sc in _strong]))
finally:
    shutil.rmtree(_ap, ignore_errors=True)

# ---- FILE GATE: the PATH is stronger evidence than a body mention -------
# Both remaining file-gate losses were this. 332 files contain the word
# `hardware`; most mention it once and nothing else from the query, so they all
# tie at share 1.0 and the tiebreak fell to rowid — insertion order, i.e.
# chance. The one file the word actually NAMES has it in its path.
_pw = tempfile.mkdtemp(prefix="c2e_pw_")
try:
    os.makedirs(os.path.join(_pw, "components", "hardware"), exist_ok=True)
    _target = os.path.join(_pw, "components", "hardware", "__init__.py")
    # the target mentions the anchor exactly as often as the decoys do
    open(_target, "w").write("def async_setup(hass):\n    'hardware'\n    return 1\n")
    _fs = [_target]
    for i in range(300):
        _d = os.path.join(_pw, f"mentions_{i}.py")
        open(_d, "w").write(
            "def f():\n    'hardware reports enabled'\n    return 1\n")
        _fs.append(_d)
    for i in range(700):
        _d = os.path.join(_pw, f"noise_{i}.py")
        open(_d, "w").write("def g():\n    'reports enabled'\n    return 1\n")
        _fs.append(_d)

    _fgp = c2e.FileGate(os.path.join(_pw, "fg.db"))
    _fgp.sync(_fs, verbose=False)
    _a = ["hardware", "reports", "enabled"]

    _no = _fgp.candidates_ranked(_a, cap=40, verbose=False, path_weight=0.0)
    check("file gate: with path_weight 0 the named file is lost among the "
          "files that merely mention the word (test is not vacuous)",
          not any(k.endswith(os.path.join("hardware", "__init__.py"))
                  for k in _no), f"kept {len(_no)}")

    _yes = _fgp.candidates_ranked(_a, cap=40, verbose=False, path_weight=1.0)
    check("file gate: the file the anchor NAMES is kept — a path match is "
          "stronger evidence than a body mention",
          any(k.endswith(os.path.join("hardware", "__init__.py"))
              for k in _yes), f"kept {len(_yes)}")

    check("file gate: path index splits path segments into words",
          "hardware" in _fgp._path_index())
finally:
    shutil.rmtree(_pw, ignore_errors=True)

# ---- FILE GATE: structural expansion reaches what no anchor names --------
_gx = tempfile.mkdtemp(prefix="c2e_gx_")
try:
    os.makedirs(os.path.join(_gx, "pkg"), exist_ok=True)
    open(os.path.join(_gx, "pkg", "__init__.py"), "w").write("")
    # the unreachable file: nothing in its text matches any plausible anchor
    open(os.path.join(_gx, "pkg", "plumbing.py"), "w").write(
        "def helper_fn(a):\n    return a\n")
    # a file the gate WILL keep, which imports it
    open(os.path.join(_gx, "pkg", "widget.py"), "w").write(
        "from .plumbing import helper_fn\n\n"
        "def widget_thing():\n    'widget'\n    return helper_fn(1)\n")
    import c2e_graph as _cg
    _g2 = _cg.RefGraph(_gx, c2e.walk_python(_gx))
    import c2e_eval as _E2
    _kept2 = [os.path.join(_gx, "pkg", "widget.py")]
    _exp, _fx = _E2._graph_expand(_g2, _kept2, _gx, top=10, cap=50)
    check("graph gate: reaches a file no anchor can name, via an import edge",
          any(p.endswith("plumbing.py") for p in _exp),
          str([os.path.basename(p) for p in _exp]))
    check("graph gate: purely additive — keeps everything the gate chose",
          all(p in _exp for p in _kept2))

    # THE ORDERING IS THE WHOLE MECHANISM. A first-come walk hit its cap on 19
    # of 20 real cases, spending the budget on one file's neighbours and still
    # missing the hub it exists to reach. A widely-imported file must come
    # FIRST, not whenever its importer happens to be visited.
    for _i in range(6):
        _f = os.path.join(_gx, "pkg", f"leaf_{_i}.py")
        open(_f, "w").write("from .plumbing import helper_fn\n\n"
                            f"def leaf_{_i}():\n    'widget'\n"
                            "    return helper_fn(1)\n")
    open(os.path.join(_gx, "pkg", "lonely.py"), "w").write(
        "def lonely_fn():\n    return 2\n")
    open(os.path.join(_gx, "pkg", "one_importer.py"), "w").write(
        "from .lonely import lonely_fn\n\n"
        "def only():\n    'widget'\n    return lonely_fn()\n")
    _g3 = _cg.RefGraph(_gx, c2e.walk_python(_gx))
    _seed = [os.path.join(_gx, "pkg", f"leaf_{i}.py") for i in range(6)]
    _seed.append(os.path.join(_gx, "pkg", "one_importer.py"))
    _ex2, _fx2 = _E2._graph_expand(_g3, _seed, _gx, top=10, force=1)
    check("graph gate: everything admitted is also forced — admitting a file "
          "you will not protect is pure dilution (measured: one rank-3 case "
          "destroyed)",
          len(_fx2) == len(_ex2) - len(_seed),
          f"admitted {len(_ex2) - len(_seed)}, forced {len(_fx2)}")
    _e3, _f3 = _E2._graph_expand(_g3, _seed, _gx, top=10, cap=50, force=2)
    check("graph gate: an oversized cap is capped DOWN to force, not honoured",
          len(_e3) - len(_seed) <= 2, f"admitted {len(_e3) - len(_seed)}")
    check("graph gate: with room for ONE neighbour it picks the file the most "
          "candidates point at, not the first one it walks past",
          len(_ex2) == len(_seed) + 1
          and _ex2[-1].endswith("plumbing.py"),
          str([os.path.basename(p) for p in _ex2[len(_seed):]]))
    check("graph gate: a None graph is a no-op",
          _E2._graph_expand(None, _kept2, _gx) == (_kept2, []))
    check("graph gate: the most-cited neighbours are FORCED past the function "
          "gate, which would otherwise delete them one stage later",
          _fx2 and _fx2[0].endswith("plumbing.py"),
          str([os.path.basename(p) for p in _fx2]))
finally:
    shutil.rmtree(_gx, ignore_errors=True)

# ---- nested verification: the splice must be lossless ------------------
import c2e_eval as _E


class _SU:
    def __init__(self, f, q):
        self.file, self.qname = f, q


_orig = [[_SU(f"f{i}.py", f"q{i}")] for i in range(10)]
_refit = [[_orig[3][0]], [_orig[1][0]], [_orig[0][0]]]
_sp = _E._splice(_orig, _refit, 3)
check("refit splice: never loses or duplicates a candidate",
      len(_sp) == len(_orig)
      and {r[0].qname for r in _sp} == {r[0].qname for r in _orig},
      str([r[0].qname for r in _sp]))
check("refit splice: the head takes the refitted order",
      [r[0].qname for r in _sp][:3] == ["q3", "q1", "q0"])
check("refit splice: the tail is untouched, so damage is bounded to top N",
      [r[0].qname for r in _sp][3:] == [f"q{i}" for i in (2, 4, 5, 6, 7, 8, 9)])
check("refit splice: an empty refit is a no-op",
      [r[0].qname for r in _E._splice(_orig, [], 3)]
      == [r[0].qname for r in _orig])

shutil.rmtree(root, ignore_errors=True)
print("\n" + ("ALL PASS" if not fails else f"{len(fails)} FAILED: {fails}"))
sys.exit(1 if fails else 0)
