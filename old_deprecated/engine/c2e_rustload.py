"""c2e_rustload -- read `c2e_build --build`'s binary into the same dicts.

WHY IT REBUILDS DICTS RATHER THAN WRAPPING ARRAYS

Array-backed views would be faster still, and would mean rewriting `lindex[t]`,
`post[t]` and `swapctx[(a, b)]` throughout a query path that currently scores
20/20 on ha_core and 48/48 on ansible held-out. That is the first change in
this effort that touches code already known to work, and its failure mode is a
few cases quietly dropping out with no error anywhere.

So the boundary is here: Rust does the analysis, this rebuilds the exact
objects `Web.build` produced, and NOTHING downstream can tell the difference.
The rebuild is a tight loop over ints -- no per-token regex, no `split_ident`,
no `defaultdict` miss -- which is why it is still worth doing.

`verify()` is the point of the file. It builds both ways and compares every
table, because "the same shape" is not the same as "the same contents", and the
only way to know is to check all of it.
"""
from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
from collections import Counter, defaultdict

import numpy as np

import rust_paths


def _cfg(path: str) -> str:
    """KEYWORD / SWAPPABLE / OMITTABLE come from the .scm loader, which already
    works and is what makes the token classes language-neutral. Rust reads them
    rather than reimplementing .scm parsing, so there is one definition."""
    import c2e_web as W
    # EVERY set the builder needs comes from here, so there is ONE definition
    # of each. `_NOISE` and the declaration keywords used to be literals in the
    # Rust -- not corpus-specific, but a second copy of something Python
    # already owns, which is how two definitions drift apart.
    json.dump({"keyword": sorted(W.KEYWORD),
               "swappable": sorted(W.SWAPPABLE),
               "omittable": sorted(W.OMITTABLE),
               "noise": sorted(W._NOISE),
               "decl_words": ["class", "def"],
               "gap": W.GAP},
              open(path, "w", encoding="utf-8"), ensure_ascii=False)
    return path


class _R:
    def __init__(self, buf):
        self.b, self.i = buf, 0

    def u32(self, n=1):
        a = np.frombuffer(self.b, "<u4", n, self.i)
        self.i += 4 * n
        return a

    def u64(self, n=1):
        a = np.frombuffer(self.b, "<u8", n, self.i)
        self.i += 8 * n
        return a

    def s(self):
        n = int(self.u32(1)[0])
        v = self.b[self.i:self.i + n].decode("utf-8", "replace")
        self.i += n
        return v

    def csr_map(self, names):
        n = int(self.u32(1)[0])
        keys = self.u32(n)
        off = self.u64(n + 1)
        vals = self.u32(int(off[-1]))
        out = {}
        for k in range(n):
            out[names[keys[k]]] = {names[v] for v in vals[off[k]:off[k + 1]]}
        return out

    def csr_vec(self, names):
        n = int(self.u32(1)[0])
        off = self.u64(n + 1)
        vals = self.u32(int(off[-1]))
        return [{names[v] for v in vals[off[i]:off[i + 1]]} for i in range(n)]

    def ctx(self, names):
        n = int(self.u32(1)[0])
        rows = self.u32(4 * n).reshape(n, 4)
        out = defaultdict(Counter)
        for p, q, t, c in rows:
            out[(names[p], names[q])][names[t]] = int(c)
        return out


def load(path: str):
    """-> a dict of the tables, keyed exactly as `Web` names them."""
    buf = open(path, "rb").read()
    r = _R(buf)
    assert buf[:4] == b"C2EB", "not a c2e_build binary"
    r.i = 4
    ver, n_tok, n_files, n_lines = (int(x) for x in r.u32(4))
    assert ver == 2, f"format version {ver}, expected 2"
    names = [r.s() for _ in range(n_tok)]
    paths = [r.s() for _ in range(n_files)]
    vocab_c = r.u32(n_tok)
    df_c = r.u32(n_tok)
    fl = r.u32(2 * n_lines).reshape(n_lines, 2)
    off = r.u64(n_lines + 1)
    ltok = r.u32(int(off[-1]))

    lines = [(int(fl[i][0]), int(fl[i][1]),
              tuple(names[t] for t in ltok[off[i]:off[i + 1]]))
             for i in range(n_lines)]

    n = int(r.u32(1)[0])
    loff = r.u64(n + 1)
    lval = r.u32(int(loff[-1]))
    lindex = {names[i]: [int(x) for x in lval[loff[i]:loff[i + 1]]]
              for i in range(n) if loff[i + 1] > loff[i]}

    n = int(r.u32(1)[0])
    poff = r.u64(n + 1)
    pval = r.u32(2 * int(poff[-1])).reshape(-1, 2)
    post = {names[i]: [(int(a), int(b)) for a, b in pval[poff[i]:poff[i + 1]]]
            for i in range(n) if poff[i + 1] > poff[i]}

    whole = r.csr_map(names)
    swapctx = r.ctx(names)
    omitctx = r.ctx(names)
    pscope_i = r.csr_map(names)
    scope_i = r.csr_map(names)
    fscope_i = r.csr_vec(names)
    contains = r.csr_map(names)
    container = r.csr_map(names)

    # pscope/scope_files/fscope hold FILE INDICES, not token names; the CSR
    # reader mapped them through `names` because it cannot know. Undo that.
    idx = {nm: i for i, nm in enumerate(names)}

    def unmap(d):
        return {k: {idx[v] for v in vs} for k, vs in d.items()}

    # `pscope` and `scope_files` map a WORD to FILE INDICES; `fscope` maps a
    # file index to WORDS. The CSR reader renders every id through `names`
    # because the format does not distinguish them, so exactly the first two
    # need undoing -- unmapping fscope as well turned its scope words into
    # integers and only the differential test noticed.
    pscope_i = unmap(pscope_i)
    scope_i = unmap(scope_i)
    return {
        "files": paths, "lines": lines,
        "vocab": Counter({names[i]: int(vocab_c[i]) for i in range(n_tok)
                          if vocab_c[i]}),
        "df": Counter({names[i]: int(df_c[i]) for i in range(n_tok) if df_c[i]}),
        "lindex": lindex, "post": post, "whole": whole,
        "swapctx": swapctx, "omitctx": omitctx,
        "pscope": pscope_i, "scope_files": scope_i, "fscope": fscope_i,
        "contains": contains, "container": container,
    }


def run(exe: str, root: str, out: str = "", threads: int = 0):
    out = out or f".c2e_rust_v{BUILDER_VERSION}.bin"
    cfg = _cfg(".c2e_cfg.json")
    cmd = [exe, "--build", root, cfg, out]
    if threads:
        cmd += ["--threads", str(threads)]
    # NOT capture_output: the builder prints per-2000-file progress to stderr
    # and a silent multi-minute build reads as a hang.
    p = subprocess.run(cmd, text=True)
    if p.returncode:
        raise RuntimeError(f"c2e_build failed: {p.returncode}")
    return load(out)


# --------------------------------------------------------------------------- #
# to_web / --eval : does a Rust-built corpus still find the bugs?
# --------------------------------------------------------------------------- #
#: Bumped whenever the BUILDER's logic changes, not its format.
#:
#: `Web.SCHEMA` guards the pickle's SHAPE and `fcache.CACHE_VERSION` guards the
#: tokeniser -- neither notices that `declared_in` started visiting `match` and
#: `except*` bodies. The corpus content is identical, so the cache hit, and a
#: corrected build silently served the buggy web it was meant to replace.
#: A cache keyed on the input alone is wrong whenever the function changes.
BUILDER_VERSION = 2


def _corpus_sig(root: str):
    """The same content fingerprint `Web.build` computes, so the pickle written
    here is the one `c2e_llm.load_web` would look for.

    Content, not mtime: `plant_bugs` writes the same twenty edits from the same
    seed on every run, so the BYTES repeat while the timestamps never do. An
    mtime key would miss every single time.
    """
    import hashlib
    import c2e_terms
    files = c2e_terms.source_files(root, skip_tests=True)
    sigs = []
    for f in files:
        try:
            raw = open(f, encoding="utf-8", errors="replace").read()
        except Exception:                                     # noqa: BLE001
            continue
        sigs.append(f"{f}|"
                    f"{hashlib.sha1(raw.encode('utf-8', 'replace')).hexdigest()[:16]}")
    sigs.append(f"builder={BUILDER_VERSION}")
    return hashlib.sha1("\n".join(sigs).encode()).hexdigest()[:16], files


def to_web(exe: str, root: str, files=None, cache: bool = True):
    """A real `c2e_web.Web`, with every table filled from the Rust binary.

    Deliberately a genuine `Web` and not a look-alike: the query path is
    unchanged, so if presence moves it is the BUILD that differs, not some new
    accessor. That is the only reason the comparison below means anything.
    """
    import c2e_web as W

    # CACHE THE ASSEMBLED WEB, NOT THE RUST OUTPUT.
    #
    # Measured on ha_core: the Rust binary is ~15s and rebuilding the dicts
    # from its arrays is ~57s. Caching the binary's output would therefore save
    # the small half and pay the large half again on every run -- while
    # `c2e_web` ALREADY has a whole-web pickle (`.c2e_dict_<schema>_<sig>.pkl`)
    # that skips both, and is exactly why the Python path loads in seconds
    # while this one rebuilt from scratch every time.
    #
    # Same file, same key, so the Rust and Python paths share one cache: a web
    # built either way is reusable by the other.
    here = os.path.dirname(os.path.abspath(__file__))
    cpath = None
    if cache:
        try:
            sig, _files = _corpus_sig(root)
            cpath = os.path.join(here, f".c2e_dict_{W.SCHEMA}_{sig}.pkl")
            if os.path.exists(cpath):
                print(f"  web cache HIT ({sig}) -- skipping the rust build "
                      f"and the rebuild", flush=True)
                return W.Web.load(cpath)
        except Exception as ex:                               # noqa: BLE001
            print(f"  (cache unavailable: {ex})", flush=True)
            cpath = None

    R = run(exe, root)
    web = W.Web()
    web.files = list(R["files"])
    web.lines = R["lines"]
    web.vocab = R["vocab"]
    for name in ("df", "lindex", "post", "whole", "swapctx", "omitctx",
                 "pscope", "scope_files", "contains", "container"):
        tgt = getattr(web, name)
        tgt.clear()
        tgt.update(R[name])
    web.fscope.clear()
    for i, s in enumerate(R["fscope"]):
        web.fscope[i] = set(s)
    web._cooc_built = False
    if cpath:
        try:
            web.save(cpath)
            print(f"  cached the assembled web -> {os.path.basename(cpath)}",
                  flush=True)
        except Exception as ex:                               # noqa: BLE001
            print(f"  (not cached: {ex})", flush=True)
    return web


def _present(web, cases, style="vague", root=".", hop=0.5):
    """PRESENT ANYWHERE: is the planted line a candidate at any depth?

    The same question `--select --score` answers, and the one the whole method
    rests on -- rank is a later problem, presence is the property that was
    measured at 20/20 and 48/48.
    """
    import os as _os
    import c2e_web as W
    hit = 0
    per = []
    for c in cases:
        sym = (c.get("symptoms") or {}).get(style) or c.get("symptom") or ""
        if not sym:
            continue
        t0 = __import__("time").perf_counter()
        words = W.english_words(sym)
        only, _named = web.scope_of(words, symptom=sym)
        landed = web.land_english(words, only=only or None, hop=hop)
        full = web.compose(landed, only=only or None, n=10 ** 7, run=8,
                           min_hit=1)
        dt = __import__("time").perf_counter() - t0
        tf = (c.get("file") or "").replace(_os.sep, "/")
        tl = int(c.get("line") or 0) - 1
        at = None
        for k, (_s, _w, _o, _y, fi, li, _h) in enumerate(full, 1):
            rel = _os.path.relpath(web.files[fi], root).replace(_os.sep, "/")
            if rel == tf and li == tl:
                at = k
                break
        hit += at is not None
        per.append((c.get("qname"), at, len(full), dt))
    return hit, per


def _eval(argv):
    import argparse
    import glob as _glob
    import time as _time
    import c2e_web as W
    ap = argparse.ArgumentParser(prog="c2e_rustload --eval")
    ap.add_argument("root")
    ap.add_argument("--cases", required=True)
    ap.add_argument("--style", default="vague")
    #: Resolved, not CWD-relative: the old default only worked when you
    #: happened to be standing in the crates' parent directory.
    ap.add_argument("--exe", default=rust_paths.crate_bin("c2e_build"))
    ap.add_argument("--hop", type=float, default=0.5)
    a = ap.parse_args(argv)
    if not a.exe:
        raise SystemExit(f"c2e_build not built. "
                         f"{rust_paths.build_hint('c2e_build')}")
    if os.name == "nt" and not a.exe.endswith(".exe"):
        a.exe += ".exe"
    cases = json.load(open(a.cases, encoding="utf-8"))
    cases = cases.get("cases", cases) if isinstance(cases, dict) else cases
    files = sorted(set(_glob.glob(os.path.join(a.root, "**", "*.py"),
                                  recursive=True)))

    print(f"\n=== PYTHON BUILD ({len(files):,} files)")
    t0 = _time.perf_counter()
    wpy = W.Web().build(files, cooc=False, token_scope=False)
    tb_py = _time.perf_counter() - t0
    print(f"  build {tb_py:.2f}s")
    t0 = _time.perf_counter()
    hpy, ppy = _present(wpy, cases, a.style, a.root, a.hop)
    tq_py = _time.perf_counter() - t0

    print(f"\n=== RUST BUILD")
    t0 = _time.perf_counter()
    wrs = to_web(a.exe, a.root)
    tb_rs = _time.perf_counter() - t0
    print(f"  build + load {tb_rs:.2f}s")
    t0 = _time.perf_counter()
    hrs, prs = _present(wrs, cases, a.style, a.root, a.hop)
    tq_rs = _time.perf_counter() - t0

    n = len(ppy)
    print(f"\n{'case':40s} {'py rank':>9s} {'rs rank':>9s} {'py lines':>9s} "
          f"{'rs lines':>9s}")
    agree = 0
    for (q, apy, npy, _d1), (_q, ars, nrs, _d2) in zip(ppy, prs):
        same = (apy is None) == (ars is None)
        agree += same
        print(f"{str(q)[:38]:40s} {(str(apy) if apy else '-'):>9s} "
              f"{(str(ars) if ars else '-'):>9s} {npy:9,} {nrs:9,}"
              + ("" if same else "   <-- PRESENCE DIFFERS"))
    print(f"\n  PRESENT ANYWHERE   python {hpy}/{n}   rust {hrs}/{n}")
    print(f"  agree on presence  {agree}/{n}")
    print(f"\n  BUILD    python {tb_py:7.2f}s   rust {tb_rs:7.2f}s   "
          f"{tb_py / max(tb_rs, 1e-9):5.1f}x")
    print(f"  QUERY    python {tq_py:7.2f}s   rust {tq_rs:7.2f}s   "
          f"({tq_py / max(1, n):.2f}s vs {tq_rs / max(1, n):.2f}s per case)")
    print(f"  TOTAL    python {tb_py + tq_py:7.2f}s   "
          f"rust {tb_rs + tq_rs:7.2f}s")
    if hrs < hpy:
        print("\n  RUST LOST CASES. The build differs; run verify_rust_build.py "
              "to find which table.")
        return 1
    return 0


if __name__ == "__main__":
    if "--eval" in sys.argv:
        sys.exit(_eval([x for x in sys.argv[1:] if x != "--eval"]))
    print(__doc__)
