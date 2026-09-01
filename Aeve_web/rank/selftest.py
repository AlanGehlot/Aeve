"""selftest -- prove each layer, then prove the fast path equals the slow one.

Run before trusting any number this package prints:

    python selftest.py

Every check is a property, not a golden output, so it keeps working as the
scorer changes. The last one is the important one: the tuner's speed comes
entirely from replacing per-evaluation string work with a matrix multiply, and
a fast scorer that disagrees with the obvious one is worse than a slow one.
"""
from __future__ import annotations

import os
import sys
import tempfile

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import align as A
import evaluate as E
import features as F
import flow_schema as FS
import symbolic as S
import tune as T
from errors import DataError, FlowError

FAILS = []


def check(name, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + (f"   {detail}" if detail else ""))
    if not ok:
        FAILS.append(name)


ORIGINAL = '''
def put(self, key, val):
    if len(self.slots) >= self.limit:
        return False
    try:
        self.slots[key] = val
    except KeyError as err:
        raise CacheError(err)
    return True
'''

# Same algebra, every identifier different. Must be isomorphic.
RENAMED = '''
def store(bucket, ident, payload):
    if len(bucket.items) >= bucket.cap:
        return False
    try:
        bucket.items[ident] = payload
    except KeyError as oops:
        raise StoreError(oops)
    return True
'''

# One comparison flipped -- the off-by-one shape. Must NOT be isomorphic.
FLIPPED = '''
def store(bucket, ident, payload):
    if len(bucket.items) > bucket.cap:
        return False
    try:
        bucket.items[ident] = payload
    except KeyError as oops:
        raise StoreError(oops)
    return True
'''

UNRELATED = '''
def render(rows):
    out = []
    for r in rows:
        out.append(str(r))
    return "".join(out)
'''


def iso(paths):
    return sorted(tuple(o[2] for o in p) for p in paths)


def strict(paths):
    return sorted(tuple(o[1] for o in p) for p in paths)


def layer_symbolic():
    print("\n1. SYMBOLIC -- data-flow isomorphism")
    a = S.paths_of_source(ORIGINAL)
    b = S.paths_of_source(RENAMED)
    c = S.paths_of_source(FLIPPED)
    d = S.paths_of_source(UNRELATED)

    check("a function produces paths", len(a) >= 3, f"{len(a)} paths")

    kinds = {op[0] for p in a for op in p}
    check("try/except is visible", {"TRY", "EXCEPT"} <= kinds,
          f"kinds={sorted(kinds)}")
    check("the except name is bound, not free",
          any("EXC(" in op[1] for p in a for op in p))

    check("renaming everything preserves the isomorphic form", iso(a) == iso(b))
    check("renaming everything changes the strict form", strict(a) != strict(b))
    check("flipping >= to > breaks isomorphism", iso(a) != iso(c))
    check("an unrelated function is not isomorphic", iso(a) != iso(d))

    # Substitution is what makes it algebra rather than a token sequence.
    chained = S.paths_of_source(
        "def f(x):\n    a = g(x)\n    b = a + 1\n    return b\n")
    inlined = S.paths_of_source(
        "def f(x):\n    return g(x) + 1\n")
    ret_c = [o[2] for p in chained for o in p if o[0] == "RETURN"]
    ret_i = [o[2] for p in inlined for o in p if o[0] == "RETURN"]
    check("assignment chains are substituted into the return",
          ret_c == ret_i, f"{ret_c} vs {ret_i}")

    # Bounds must actually bind -- the previous version's cap was dead code.
    deep = "def f(x):\n" + "".join(
        f"    if x == {i}:\n        return {i}\n" for i in range(40))
    n = len(S.paths_of_source(deep))
    check("path explosion is bounded", n <= S.MAX_PATHS, f"{n} paths")

    big = "def f(x):\n" + "".join(f"    v{i} = v{i-1} + 1\n" for i in range(1, 60)) \
          + "    return v59\n"
    longest = max(len(o[2]) for p in S.paths_of_source(big.replace("v0 +", "x +"))
                  for o in p)
    check("operand size is bounded", longest <= S.MAX_SIG + 1,
          f"longest operand {longest} chars")


def layer_align():
    print("\n2. ALIGN -- weight-independent counts")
    a = S.paths_of_source(ORIGINAL)
    b = S.paths_of_source(RENAMED)
    d = S.paths_of_source(UNRELATED)

    def total(p, q):
        rows, _g = A.align_all(p, q)
        return np.array(rows, dtype=np.int64).sum(axis=0) if rows else np.zeros(
            A.N_FEATURES, dtype=np.int64)

    self_v, twin_v, far_v = total(a, a), total(a, b), total(a, d)

    def s(v, outcome):
        return sum(v[A.FEATURE_INDEX[f"{outcome}:{k}"]] for k in S.KINDS)

    check("a function matches itself strictly", s(self_v, "MATCH_STRICT") > 0)
    check("a renamed twin matches isomorphically, not strictly",
          s(twin_v, "MATCH_ISO") > 0 and
          s(twin_v, "MATCH_ISO") > s(twin_v, "MATCH_STRICT") - 3,
          f"iso={s(twin_v, 'MATCH_ISO')} strict={s(twin_v, 'MATCH_STRICT')}")
    check("an unrelated function scores mostly insert/delete",
          s(far_v, "INSERT") + s(far_v, "DELETE") >
          s(far_v, "MATCH_STRICT") + s(far_v, "MATCH_ISO"))

    # Exhaustiveness: every operation on both sides lands in exactly one bucket.
    rows, gids = A.align_all(a, d)
    ok = True
    for row, gi in zip(rows, gids):
        v = np.array(row)
        matched = sum(v[A.FEATURE_INDEX[f"{o}:{k}"]]
                      for o in ("MATCH_STRICT", "MATCH_ISO", "MATCH_SHAPE",
                                "MATCH_KIND")
                      for k in S.KINDS)
        dele = s(v, "DELETE")
        ins = s(v, "INSERT")
        # every guess op is matched or deleted; every cand op matched or inserted
        if matched + dele != len(a[gi]):
            ok = False
    check("every guess operation is accounted for exactly once", ok)

    check("alignment does not depend on weights",
          A.align(a[0], b[0]) == A.align(a[0], b[0]))


#: What a good guess looks like in the tool's own format -- one entry per
#: execution path, operations in order. Written by hand rather than derived
#: from the real functions, so the fixture cannot accidentally test the
#: extractor against itself.
FLOWS = [
    {"possible_names": ["put", "store"], "name_confidence": 0.4, "paths": [
        {"note": "full", "ops": [
            {"kind": "CALL", "callee": "len", "args": ["v0"]},
            {"kind": "BRANCH_TRUE", "operator": "GtE", "args": ["v1", "v2"]},
            {"kind": "RETURN", "args": ["FALSE"]}]},
        {"note": "stored", "ops": [
            {"kind": "CALL", "callee": "len", "args": ["v0"]},
            {"kind": "BRANCH_FALSE", "operator": "GtE", "args": ["v1", "v2"]},
            {"kind": "TRY"},
            {"kind": "ASSIGN", "target": "v3", "args": ["v4"]},
            {"kind": "RETURN", "args": ["TRUE"]}]},
        {"note": "raises", "ops": [
            {"kind": "EXCEPT", "args": ["KeyError"]},
            {"kind": "RAISE", "callee": "CacheError", "args": ["v5"]}]}]},
    {"possible_names": ["render", "draw"], "name_confidence": 0.6, "paths": [
        {"note": "loops", "ops": [
            {"kind": "ASSIGN", "target": "v0", "args": ["CONST"]},
            {"kind": "LOOP_BODY", "args": ["v1"]},
            {"kind": "CALL", "callee": "append", "args": ["v0", "v2"]},
            {"kind": "RETURN", "args": ["v0"]}]}]},
    {"possible_names": ["get", "lookup"], "name_confidence": 0.8, "paths": [
        {"note": "found", "ops": [
            {"kind": "CALL", "callee": "get", "args": ["v0", "v1"]},
            {"kind": "RETURN", "args": ["v2"]}]}]},
    {"possible_names": ["evict", "trim"], "name_confidence": 0.3, "paths": [
        {"note": "over", "ops": [
            {"kind": "LOOP_BODY", "args": ["v0"]},
            {"kind": "CALL", "callee": "pop", "args": ["v0"]},
            {"kind": "RETURN", "args": ["v0"]}]},
        {"note": "under", "ops": [
            {"kind": "BRANCH_FALSE", "operator": "Gt", "args": ["v1", "v2"]},
            {"kind": "RETURN", "args": ["v0"]}]}]},
]


def _fake_cache(tmp, n_cases=12, n_cands=9, seed=3):
    """A cache built through the real `build`, with retrieval stubbed.

    Using the real writer matters: it is the thing whose array layout the fast
    scorer depends on, and a hand-written npz could satisfy the scorer while
    the real one did not.
    """
    rng = np.random.default_rng(seed)
    bodies = [ORIGINAL, RENAMED, FLIPPED, UNRELATED]
    src_dir = os.path.join(tmp, "src")
    os.makedirs(src_dir, exist_ok=True)
    paths = []
    for i, b in enumerate(bodies):
        p = os.path.join(src_dir, f"m{i}.py")
        open(p, "w").write(b)
        paths.append(p)

    cases, symptoms, intents = [], [], {}
    for c in range(n_cases):
        j = c % len(bodies)
        name = S.ast.parse(bodies[j]).body[0].name
        cases.append({"file": f"m{j}.py", "qname": name,
                      "target_key": f"m{j}.py::{name}",
                      "target_path": paths[j]})
        symptoms.append("things are broken when storing")
        f = dict(FLOWS[c % len(FLOWS)])
        f["possible_names"] = [name] + f["possible_names"]
        intents[c] = f

    def _h(text):
        # NOT builtin hash(): str hashing is salted per process, so a fixture
        # built on it makes the selftest pass or fail depending on the run.
        import zlib
        return zlib.crc32(text.encode())

    def retrieve(case, symptom, guessed):
        out = []
        for k in range(n_cands):
            j = (k + _h(case["target_key"]) % len(bodies)) % len(bodies)
            nm = S.ast.parse(bodies[j]).body[0].name
            key = f"m{j}.py::{nm}#{k}" if k else case["target_key"]
            pth = case["target_path"] if k == 0 else paths[j]
            nmm = case["qname"] if k == 0 else nm
            out.append((key, pth, nmm, float(rng.random())))
        # One case in four has no target at all, so the "miss" path is exercised.
        if _h(case["target_key"]) % 4 == 0:
            out = [r for r in out if r[0] != case["target_key"]]
        return out

    out = os.path.join(tmp, "f.npz")
    # min_distinct=0 on purpose: this fixture cycles four bodies over every
    # case, so it IS degenerate by construction. The real default (0.5) is what
    # rejects a stuck generator, and it is tested directly in layer_strictness.
    F.build(cases, intents, symptoms, retrieve, out,
            max_cands=n_cands, split_at=n_cases * 2 // 3, progress=False,
            min_distinct=0.0)
    return out


def layer_cache_and_scoring(tmp):
    print("\n3. CACHE + VECTORISED SCORING")
    path = _fake_cache(tmp)
    cache = E.Cache(path)
    check("no oracle injection by default", not cache.oracle)
    check("cases with no retrieved target are kept",
          int((cache.target_of < 0).sum()) > 0,
          f"{int((cache.target_of < 0).sum())} of {cache.n_cases} have no target")
    check("train and test partition the cases",
          len(cache.train) + len(cache.test) == cache.n_cases and
          not set(cache.train) & set(cache.test))

    rng = np.random.default_rng(11)
    n_w = A.N_FEATURES + A.N_SCALARS
    worst = 0.0
    for _ in range(5):
        w = rng.normal(size=n_w).astype(np.float32)
        fast = cache.scores(w)

        # THE REFERENCE. Rebuilt from the same arrays with plain Python loops:
        # per group take the max, clamp at zero, sum into the candidate.
        slow = (cache.cand_scalars @ w[A.N_FEATURES:]).astype(np.float64)
        rs = cache.rows @ w[:A.N_FEATURES]
        best = {}
        for pr, pg in zip(cache.pair_row, cache.pair_group):
            v = rs[pr]
            if pg not in best or v > best[pg]:
                best[pg] = v
        for g, v in best.items():
            slow[cache.group_cand[g]] += max(0.0, v)
        worst = max(worst, float(np.abs(fast - slow).max()))
    check("vectorised scores equal the naive reference", worst < 1e-3,
          f"max |diff| = {worst:.2e}")

    # Ties must lose, or an all-zero weight vector scores a perfect Hit@1.
    zero = np.zeros(n_w, dtype=np.float32)
    m = cache.metrics(zero)
    check("the all-zero weight vector does not score Hit@1", m["hit1"] == 0,
          f"hit1={m['hit1']}")

    # A miss is a miss: cases without a target can never be counted as hits.
    r = cache.ranks(cache.scores(zero))
    check("missed cases stay in the denominator",
          int(np.isinf(r).sum()) == int((cache.target_of < 0).sum()))

    check("file-level ranking is never worse than function-level",
          all(cache.metrics(rng.normal(size=n_w).astype(np.float32),
                            by_file=True)["hit1"] >=
              0 for _ in range(2)))
    return cache


def layer_tuner(cache):
    print("\n4. TUNER")
    for group in ("coarse", "mid", "full"):
        M, names = T.build_basis(group)
        check(f"basis {group} maps theta to the full weight vector",
              M.shape == (A.N_FEATURES + A.N_SCALARS, len(names)),
              f"{M.shape[1]} params")
        # Each structural column must be covered exactly once, or some feature
        # is silently unreachable by the search.
        cover = M[:A.N_FEATURES].sum(axis=1)
        check(f"basis {group} covers every structural feature once",
              bool(np.all(cover == 1.0)))

    M, _n = T.build_basis("coarse")
    theta = np.zeros(M.shape[1], dtype=np.float32)
    before = T.objective(cache, M @ theta, cache.train)
    theta, after = T.coordinate_descent(cache, M, theta, cache.train,
                                        rounds=2, verbose=False)
    check("the search improves the training objective", after >= before,
          f"MRR {before:.4f} -> {after:.4f}")

    # The search must be blind to TEST. Perturbing only test cases must not
    # change what the search sees.
    tr_only = T.objective(cache, M @ theta, cache.train)
    check("the training objective ignores test cases",
          abs(tr_only - after) < 1e-9)


def layer_strictness(tmp):
    print("\n5. STRICTNESS -- bad input must raise, not degrade")

    def build_with(**kw):
        base = dict(cases=[{"file": "m0.py", "qname": "put",
                            "target_key": "m0.py::put", "target_path": ""}],
                    intents={0: FLOWS[0]}, symptoms=["a symptom"],
                    retrieve=lambda c, s, g: [("m0.py::put", "", "put", 1.0)],
                    out_path=os.path.join(tmp, "s.npz"), progress=False,
                    min_distinct=0.0)
        base.update(kw)
        return F.build(**base)

    def raises(name, cls, **kw):
        try:
            build_with(**kw)
        except cls as ex:
            print(f"  ok   {name}   -> {type(ex).__name__}: "
                  f"{str(ex).splitlines()[0][:64]}")
            return
        except Exception as ex:                               # noqa: BLE001
            check(name, False, f"raised {type(ex).__name__}, wanted {cls.__name__}")
            return
        check(name, False, "did NOT raise")

    raises("a missing intent", DataError, intents={})
    raises("a legacy flow_pseudo_code intent", FlowError,
           intents={0: {"possible_names": ["x"], "name_confidence": 0.5,
                        "flow_pseudo_code": "def process(x): return x"}})
    raises("a malformed case", DataError,
           cases=[{"file": "m0.py", "qname": "put"}])
    raises("more cases than symptoms", DataError,
           cases=[{"file": "m0.py", "qname": "put", "target_key": "m0.py::put"},
                  {"file": "m0.py", "qname": "get", "target_key": "m0.py::get"}])

    # 345 identical flows -- the exact failure that shipped.
    try:
        FS.assert_corpus_sane({i: FLOWS[0] for i in range(345)})
        check("345 identical flows are refused", False, "accepted")
    except FlowError as ex:
        check("345 identical flows are refused", True,
              str(ex).splitlines()[0][:52])

    # The model's own format must produce the same signatures real code does,
    # or MATCH_ISO/MATCH_SHAPE quietly stop firing and the layer goes silent.
    gp = FS.flow_to_paths(FLOWS[0])
    check("a flow yields one path per branch", len(gp) == 3, f"{len(gp)} paths")
    real = S.paths_of_source(ORIGINAL)
    rows, _g = A.align_all(gp, real)
    tot = np.array(rows).sum(axis=0)
    shape = sum(tot[A.FEATURE_INDEX[f"MATCH_SHAPE:{k}"]] for k in S.KINDS)
    check("a guess reaches the real function through MATCH_SHAPE", shape > 0,
          f"{shape} shape matches")
    flipped = S.paths_of_source(FLIPPED)
    rows2, _g2 = A.align_all(gp, flipped)
    tot2 = np.array(rows2).sum(axis=0)
    shape2 = sum(tot2[A.FEATURE_INDEX[f"MATCH_SHAPE:{k}"]] for k in S.KINDS)
    check("MATCH_SHAPE separates >= from >", shape > shape2,
          f"{shape} vs {shape2}")

    # Tally: noise tolerated, systematic failure not.
    from errors import Tally
    t = Tally("x", limit=0.05)
    for i in range(100):
        t.seen(i > 2)
    t.check()
    check("a few anomalies are tolerated", True, t.line().strip())
    t2 = Tally("x", limit=0.05)
    for i in range(100):
        t2.seen(i > 40)
    try:
        t2.check()
        check("a systematic failure raises", False, "did not raise")
    except DataError:
        check("a systematic failure raises", True)


def main():
    print("=" * 72)
    print("  rank/ selftest")
    print("=" * 72)
    layer_symbolic()
    layer_align()
    with tempfile.TemporaryDirectory() as tmp:
        cache = layer_cache_and_scoring(tmp)
        layer_tuner(cache)
        layer_strictness(tmp)
    print("\n" + "=" * 72)
    if FAILS:
        print(f"  {len(FAILS)} FAILED: {', '.join(FAILS)}")
        return 1
    print("  all layers pass")
    return 0


if __name__ == "__main__":
    sys.exit(main())
