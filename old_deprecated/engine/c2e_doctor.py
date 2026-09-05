"""
c2e_doctor — everything that has silently broken this pipeline before, checked
in one place, before an eval spends half an hour measuring the wrong thing.

WHY THIS EXISTS
    Every serious failure in this pipeline so far was silent. Not one raised.
    A stale Rust binary rendered the whole repo while reporting 400 files. A
    cache wrote keys it could never read back. A damaged corpus contributed
    zero units and said nothing. An os.sep comparison made every ground-truth
    lookup miss. Each cost a full 20-case run to discover, and each was
    obvious the moment anything measured it.

    So: measure them all, up front, cheaply. Every check below corresponds to a
    bug that actually happened.

    python c2e_doctor.py D:\\ha_core
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import code2english as c2e  # noqa: E402
import rust_paths  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
PROBLEMS: list = []


def _crates() -> list:
    """Every crate this checkout has, by directory name.

    Discovered rather than listed, so a new crate is checked the day it is
    added and a removed one stops being reported. Both the current `rust/`
    layout and the legacy beside-the-module one, because a doctor that reports
    nothing on an old checkout is worse than one that reports too much.
    """
    seen: list = []
    for d in (rust_paths.rust_dir(), HERE):
        if not d or not os.path.isdir(d):
            continue
        for n in sorted(os.listdir(d)):
            if (n not in seen
                    and os.path.isfile(os.path.join(d, n, "Cargo.toml"))):
                seen.append(n)
    return seen


def bad(msg: str) -> None:
    PROBLEMS.append(msg)
    print(f"  !! {msg}", flush=True)


def head(t: str) -> None:
    print(f"\n=== {t} " + "=" * max(0, 64 - len(t)), flush=True)


def code_stamp() -> str:
    h = hashlib.sha1()
    for f in ("code2english.py", "c2e_eval.py"):
        try:
            h.update(open(os.path.join(HERE, f), "rb").read())
        except OSError:
            pass
    return h.hexdigest()[:10]


def check_env() -> None:
    head("environment")
    print(f"  python      : {sys.version.split()[0]}")
    print(f"  code stamp  : {code_stamp()}   (must change when you edit "
          f"code2english.py or c2e_eval.py)")
    try:
        import torch
        print(f"  torch       : {torch.__version__}  cuda={torch.cuda.is_available()}")
    except Exception as e:
        bad(f"torch unavailable ({type(e).__name__}) — the vector ranker cannot run")
    for mod in ("sentence_transformers", "onnxruntime", "model2vec"):
        try:
            __import__(mod)
            print(f"  {mod:<12}: present")
        except Exception:
            print(f"  {mod:<12}: absent")


def check_binaries() -> None:
    """The stale-binary bug: source newer than the exe, and nothing rebuilt it.

    This cost an entire 20-case run. `run_eval.bat` only built when the exe was
    ABSENT, so an exe predating `--files -` sat there ignoring the flag and
    rendering all 18,468 files while reporting 400.
    """
    head("rust binaries vs their source")
    #: EVERY crate, not the two that happened to be wired when this was
    #: written. A crate nobody checks is a crate nobody notices is unbuilt --
    #: `c2e_index` had never been built on this machine and nothing said so.
    #: The list is discovered, so adding a crate needs no edit here.
    crates = _crates()
    #: WHERE THEY WERE FOUND, not whether `rust/` exists. Once the crates sit
    #: beside the Python they accelerate there IS no rust dir, and printing
    #: "NOT FOUND" for a layout that is working reads as a fault.
    _first = rust_paths.crate_dir(crates[0]) if crates else None
    print(f"  crates in   : "
          f"{os.path.dirname(_first) if _first else 'NOT FOUND'}")
    if not crates:
        #: Not "no crates to check" -- it means the resolver found nothing,
        #: which is exactly the state that made two built binaries invisible.
        bad("no Rust crates found. The Python fallback will be used for "
            "everything, silently. Set AEVE_RUST_DIR, or check that "
            f"{os.path.join(rust_paths.repo_root() or '<repo>', 'rust')} exists.")
    for crate in crates:
        st, got, src = rust_paths.crate_status(crate)
        if st == "no_source":
            print(f"  {crate:<12}: no sources found")
        elif st == "not_built":
            bad(f"{crate}: NOT BUILT — {rust_paths.build_hint(crate)}")
        elif st == "stale":
            age = (os.path.getmtime(src) - os.path.getmtime(got)) / 60.0
            bad(f"{crate}: STALE — {os.path.basename(src)} is {age:.0f} min "
                f"newer than the binary. Rebuild before trusting any result.")
        else:
            print(f"  {crate:<12}: up to date ({os.path.basename(got)})")


def check_corpus(root: str) -> None:
    """Files that parse in neither renderer contribute nothing, invisibly.

    On ha_core this found ~21 files per 500 with `except (A, B):` rewritten to
    `except A, B:` -- Python 2 syntax. Every bug in them is unreachable, and
    recall was being measured against a corpus with holes in it.
    """
    head("corpus integrity")
    t0 = time.time()
    files = c2e.walk_python(root)
    print(f"  {len(files)} .py file(s) under {root}")
    import ast
    broken, withdefs = [], 0
    for f in files:
        try:
            with open(f, "r", encoding="utf-8", errors="replace") as fh:
                src = fh.read()
        except OSError:
            continue
        if "def " not in src:
            continue
        withdefs += 1
        try:
            ast.parse(src)
        except SyntaxError as e:
            broken.append((os.path.relpath(f, root), e.lineno, e.msg))
    print(f"  {withdefs} file(s) define functions;  scanned in {time.time()-t0:.1f}s")
    if broken:
        bad(f"{len(broken)} FILE(S) DO NOT PARSE ({100*len(broken)/max(1,withdefs):.1f}%"
            f" of the corpus is unreachable)")
        kinds = {}
        for _, _, msg in broken:
            kinds[msg] = kinds.get(msg, 0) + 1
        for msg, n in sorted(kinds.items(), key=lambda kv: -kv[1])[:5]:
            print(f"       {n:>4}x  {msg}")
        for rel, ln, msg in broken[:5]:
            print(f"       {rel}:{ln}")
        if len(broken) > 5:
            print(f"       ... and {len(broken)-5} more")
        print(f"       if this is a git checkout:  git -C {root} checkout -- .")
    else:
        print("  every file with functions parses")
    return broken


def check_git(root: str) -> None:
    head("corpus provenance")
    try:
        r = subprocess.run(["git", "-C", root, "status", "--porcelain"],
                           capture_output=True, text=True, timeout=120)
    except Exception as e:
        print(f"  git unavailable ({type(e).__name__}); skipping")
        return
    if r.returncode != 0:
        print("  not a git repo; skipping")
        return
    dirty = [l for l in r.stdout.splitlines() if l.strip()]
    if dirty:
        bad(f"{len(dirty)} file(s) modified in {root}. Planted bugs account for "
            f"~20; anything beyond that is contamination from an earlier run.")
        for l in dirty[:8]:
            print(f"       {l}")
        if len(dirty) > 8:
            print(f"       ... and {len(dirty)-8} more")
    else:
        print("  working tree clean")


def check_renderers(root: str, limit: int) -> None:
    """The two renderers must agree on the text -- it is the cache key -- and
    the production path must not lose files the Python path keeps."""
    head(f"renderer agreement (first {limit} files)")
    files = c2e.walk_python(root)[:limit]
    t0 = time.time()
    rs, _ = c2e.build_index(root, only_files=files, verbose=True, use_rust=True)
    t_rs = time.time() - t0
    t0 = time.time()
    py, _ = c2e.build_index(root, only_files=files, verbose=False, use_rust=False)
    t_py = time.time() - t0
    print(f"  rust path  : {len(rs):>6} units  {t_rs:5.1f}s")
    print(f"  python path: {len(py):>6} units  {t_py:5.1f}s")
    krs = {(u.file, u.qname): u for u in rs}
    kpy = {(u.file, u.qname): u for u in py}
    missing = set(kpy) - set(krs)
    extra = set(krs) - set(kpy)
    if missing:
        bad(f"{len(missing)} unit(s) the production path LOSES "
            f"(e.g. {sorted(missing)[0]})")
    if extra:
        bad(f"{len(extra)} unit(s) only the rust path produces "
            f"(e.g. {sorted(extra)[0]})")
    diff = [k for k in set(krs) & set(kpy)
            if krs[k].english != kpy[k].english or krs[k].context != kpy[k].context
            or krs[k].line != kpy[k].line]
    if diff:
        bad(f"{len(diff)} unit(s) DIFFER in text or line — chunk text is the "
            f"embedding cache key, so this re-embeds the repo and can hand you "
            f"a wrong file:line (e.g. {diff[0]})")
    if not (missing or extra or diff):
        print("  identical: same units, same text, same lines")


def check_paths(root: str) -> None:
    head("path spelling")
    files = c2e.walk_python(root)[:40]
    u, _ = c2e.build_index(root, only_files=files, verbose=False)
    bs = [x.file for x in u if "\\" in x.file]
    if bs:
        bad(f"{len(bs)} Unit.file value(s) contain a backslash "
            f"(e.g. {bs[0]!r}). Path comparisons will miss silently.")
    else:
        print("  all Unit.file values use '/'")


def check_analyzers(root: str) -> None:
    """ARCH #6: ONE CONCEPT, TWO IMPLEMENTATIONS, NO SHARED DEFINITION.

    "What are this function's keywords" is defined twice -- Rust `extract()`
    and Python `keywords_of()` -- in two languages, with nothing forcing them
    to agree. That is not a bug, it is a bug FACTORY, and it has now produced
    at least three draws:

      * `update`, `list`, `data`, `async` stopworded by one side and not the
        other, so those functions could never match anything;
      * the declaration name run through the body stoplist, so `_update_list`
        indexed as ["version", "override"];
      * the file path indexed by the FILE gate and discarded by the FUNCTION
        gate, which lost five of twenty cases outright.

    THE CONTRACT, and why it is not "make them identical". Rust is parser-free
    for speed and Python needs the AST for correctness; that difference is
    load-bearing and will not go away. So they are ORDERED instead: Rust is the
    index, Python is the query, and **Rust must not drop a word Python keeps**.
    A word only Python emits is unmatchable by construction -- the query asks
    for something the index cannot contain. A word only RUST emits is harmless
    and now expected, because the path words are deliberately Rust-only.

    Jaccard was the wrong metric for exactly that reason: it scored the fix as
    a regression, because adding the path words to one side lowers the overlap
    while making the system strictly better. Directional violation is the
    measurement that matches the contract.
    """
    head("extractor contract (rust index must not drop what python queries)")
    exe = c2e.FunctionGate._rust_binary()
    if not exe:
        bad("c2e_extract not built; cannot compare")
        return
    files = c2e.walk_python(root)[:150]
    units, _ = c2e.build_index(root, only_files=files, verbose=False)
    pyk = {}
    for u in units:
        pyk.setdefault(f"{u.file}::{u.qname.rsplit('.',1)[-1]}",
                       set(w.lower() for w in c2e.keywords_of(u)))
    try:
        out = subprocess.run([exe, root, "--ext", "py"], capture_output=True,
                             text=True, encoding="utf-8", errors="replace",
                             timeout=900).stdout
    except Exception as e:
        bad(f"c2e_extract failed ({type(e).__name__})")
        return
    rsk = {}
    for line in out.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        rsk[f"{d['file']}::{d['name']}"] = set(w.lower() for w in d["kw"])
    common = [k for k in pyk if k in rsk]
    if not common:
        bad("no overlapping units; cannot compare analyzers")
        return
    viol, only_py, only_rs, worst = [], 0, 0, []
    for k in common:
        a, b = pyk[k], rsk[k]
        missing = a - b
        if a:
            viol.append(len(missing) / len(a))
        only_py += len(missing)
        only_rs += len(b - a)
        if missing:
            worst.append((len(missing) / len(a), k, sorted(missing)[:6]))
    rate = sum(viol) / len(viol)
    print(f"  {len(common)} shared function(s)")
    print(f"  contract violation: rust drops {rate:.0%} of the words python "
          f"keeps ({only_py} word(s) total)")
    print(f"  rust-only words: {only_rs} — EXPECTED, the path words live here")
    # PATH WORDS ARE THE POINT, so prove they arrived rather than assuming it.
    withpath = sum(1 for k in common
                   if rsk[k] & set(k.split("::")[0].replace(".py", "")
                                   .replace("/", " ").replace("_", " ").split()))
    print(f"  functions whose rust bag contains a path word: "
          f"{withpath}/{len(common)}")
    if withpath < 0.9 * len(common):
        bad(f"only {withpath} of {len(common)} functions carry their own path "
            f"in the keyword index. The FILE gate ranks on the path and the "
            f"FUNCTION gate then cannot see it, which is precisely the "
            f"asymmetry that lost 5 of 20 cases with zero term overlap.")
    if rate > 0.25:
        worst.sort(reverse=True)
        for _, k, ws in worst[:5]:
            print(f"    {k[-64:]}  missing: {', '.join(ws)}")
        bad(f"rust drops {rate:.0%} of python's query words. Those words are "
            f"unmatchable by construction: the query asks for something the "
            f"index cannot contain, and the miss looks like irrelevance.")


def check_cache(root: str) -> None:
    """The cache wrote keys it could never read back, so it never hit once."""
    head("embedding cache")
    import numpy as np
    p = c2e._cache_path(root, "doctor", "words").replace(".npz", ".db")
    for f in (p, p + "-wal", p + "-shm"):
        if os.path.exists(f):
            try:
                os.remove(f)
            except OSError:
                pass
    calls = {"n": 0}

    def fake(texts):
        calls["n"] += len(texts)
        return np.asarray([[float(len(t) % 71), 1.0, 2.0] for t in texts],
                          dtype="float32")
    fake.model_name = "doctor"
    fake.max_seq_length = 192          # the value that broke every lookup
    texts = [f"chunk number {i} of the doctor cache probe" for i in range(64)]
    c2e.embed_texts(texts, fake, p, verbose=False)
    first = calls["n"]
    c2e.embed_texts(texts, fake, p, verbose=False)
    second = calls["n"] - first
    if second:
        bad(f"cache MISSED on an identical second pass ({second}/{len(texts)} "
            f"re-embedded). Every query is paying full price.")
    else:
        print(f"  hit: {first} embedded on the first pass, 0 on the second")
    for f in (p, p + "-wal", p + "-shm"):
        if os.path.exists(f):
            try:
                os.remove(f)
            except OSError:
                pass


def check_indexes(root: str) -> None:
    head("on-disk indexes")
    for label, mode in (("file gate", "gate"), ("function gate", "fgate"),
                        ("vector cache", "vec")):
        p = c2e._cache_path(root, mode, "words").replace(".npz", ".db")
        if os.path.exists(p):
            mb = os.path.getsize(p) / 1e6
            print(f"  {label:<14}: {mb:8.1f} MB  {os.path.basename(p)}")
        else:
            print(f"  {label:<14}: absent (will be built on the next run)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("root")
    ap.add_argument("--limit", type=int, default=400,
                    help="files for the renderer-agreement check")
    a = ap.parse_args()

    print(f"c2e_doctor  {time.strftime('%Y-%m-%d %H:%M:%S')}")
    check_env()
    check_binaries()
    check_git(a.root)
    check_corpus(a.root)
    check_paths(a.root)
    check_renderers(a.root, a.limit)
    check_analyzers(a.root)
    check_cache(a.root)
    check_indexes(a.root)

    head("verdict")
    if not PROBLEMS:
        print("  nothing wrong found. An eval run now measures what you think "
              "it measures.")
        return 0
    print(f"  {len(PROBLEMS)} problem(s) — every one of these has silently "
          f"invalidated a full eval run before:")
    for i, p in enumerate(PROBLEMS, 1):
        print(f"   {i}. {p}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
