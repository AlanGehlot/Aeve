"""Find a Rust crate's binary and sources, wherever the repo keeps them.

FOUR CALL SITES EACH HARDCODED `<this dir>/<crate>/target/release/`, and the
restructure that moved the crates into `rust/` broke all four at once --
silently, because every caller has a Python fallback and a fallback that works
looks exactly like a binary that ran. Two built, verified crates sat unused for
a week.

So the search is ordered, explicit, and in one place. A layout change can now
break it only once, and `crate_bin` returning None is the single fact every
caller tests.

Nothing here names a project, a corpus or a crate: `crate_bin("anything")`
works, and the only assumptions are that a Rust crate builds to
`<crate>/target/release/<crate>` and that the repo root is the nearest ancestor
holding a `pyproject.toml` or `.git`.

ORDER, and why:
  1. $AEVE_RUST_DIR   -- the one thing a machine can set without editing the
                         repo, so it wins. A CI box or a cross-compiled
                         checkout needs no patch.
  2. <repo root>/rust -- where the crates live now.
  3. <this dir>/...   -- where they lived before the restructure. Kept so an
                         old checkout keeps working rather than silently
                         falling back to Python.
  4. PATH             -- an installed binary.
"""
from __future__ import annotations

import os
from shutil import which

#: Files that mark a repository root. `.git` alone is not enough: a submodule
#: or a vendored copy has one too, and stopping there finds the wrong root.
_MARKERS = ("pyproject.toml", ".git")

_HERE = os.path.dirname(os.path.abspath(__file__))


def repo_root(start: str | None = None) -> str | None:
    """Nearest ancestor of `start` holding a marker file, or None."""
    d = os.path.dirname(os.path.abspath(start or __file__))
    while True:
        if any(os.path.exists(os.path.join(d, m)) for m in _MARKERS):
            return d
        p = os.path.dirname(d)
        if p == d:
            return None
        d = p


def rust_dir() -> str | None:
    """The directory holding the crates, or None."""
    env = os.environ.get("AEVE_RUST_DIR")
    if env and os.path.isdir(env):
        return env
    r = repo_root()
    if r:
        q = os.path.join(r, "rust")
        if os.path.isdir(q):
            return q
    return None


def _exe(name: str) -> str:
    return name + (".exe" if os.name == "nt" else "")


def crate_dir(crate: str) -> str | None:
    """The crate's own directory (the one holding `Cargo.toml`), or None."""
    for base in (rust_dir(), _HERE):
        if not base:
            continue
        q = os.path.join(base, crate)
        if os.path.isdir(q):
            return q
    return None


def crate_bin(crate: str) -> str | None:
    """Absolute path to a built crate binary, or None if it is not built.

    None means "not built HERE" -- it never means "this crate does not exist",
    so a caller that falls back to Python on None is correct.
    """
    exe = _exe(crate)
    cands = []
    rd = rust_dir()
    if rd:
        cands.append(os.path.join(rd, crate, "target", "release", exe))
    cands.append(os.path.join(_HERE, crate, "target", "release", exe))  # legacy
    cands.append(os.path.join(_HERE, exe))                              # legacy
    for c in cands:
        if os.path.isfile(c):
            return c
    return which(crate)


def crate_src(crate: str) -> str | None:
    """The crate's NEWEST source file, or None.

    Newest, not `main.rs`: staleness is "any source is newer than the binary",
    and a crate with six modules that is stale in `build.rs` is just as stale.
    Checking only `main.rs` is how a stale binary passes a staleness check.
    """
    d = crate_dir(crate)
    if not d:
        return None
    src = os.path.join(d, "src")
    if not os.path.isdir(src):
        return None
    best, best_t = None, -1.0
    for dirpath, _dirs, names in os.walk(src):
        for n in names:
            if not n.endswith(".rs"):
                continue
            p = os.path.join(dirpath, n)
            try:
                t = os.path.getmtime(p)
            except OSError:
                continue
            if t > best_t:
                best, best_t = p, t
    return best


def crate_status(crate: str) -> tuple[str, str | None, str | None]:
    """('ok' | 'stale' | 'not_built' | 'no_source', binary, newest source)."""
    b, s = crate_bin(crate), crate_src(crate)
    if s is None:
        return ("no_source" if b is None else "ok"), b, s
    if b is None:
        return "not_built", b, s
    try:
        return ("stale" if os.path.getmtime(s) > os.path.getmtime(b)
                else "ok"), b, s
    except OSError:
        return "ok", b, s


def build_hint(crate: str) -> str:
    """The exact command that builds this crate, with a real path in it."""
    d = crate_dir(crate)
    return (f"cd {d} && cargo build --release" if d
            else f"cargo build --release  (crate '{crate}' not found)")


#: THE CRATES THAT ARE STILL ON A CODE PATH.
#:
#: `c2e_extract` and `c2e_render` were the Rust ports OF the renderer and moved
#: to `old_deprecated/` with it, so a status table that still listed them
#: reported "missing" for two crates nothing wants and read as a broken build.
#: `c2e_build` stays: it is the tokeniser port, and `--selftest` is what proves
#: a Rust tokeniser agrees with the Python one -- which is the next thing that
#: has to be true, not something already retired.
LIVE_CRATES = ["c2e_index", "c2e_build"]


if __name__ == "__main__":
    import sys
    names = sys.argv[1:] or LIVE_CRATES
    print(f"repo root : {repo_root()}")
    print(f"rust dir  : {rust_dir()}")
    for c in names:
        st, b, s = crate_status(c)
        print(f"  {c:<12} {st:<10} {b or '-'}")
