"""Where does one case actually spend its seconds? EXCLUSIVE time, per stage.

WHY NOT JUST TIME THE STAGES. `land_struct` calls `derive_bridge`, which calls
`pieces_of` 260,000 times, and the stage markers report all three inside one
number. A table where the parts add up to more than the whole tells you
nothing about what to port, so every timer here subtracts the time spent
inside timers below it: the SELF column is the work that function does
itself, and it is the column that answers "what would Rust actually save".

    python profile_stages.py <corpus-root> ["the bug report text"]

Reads the same environment the pipeline reads (RIG_ROOT, RIG_CN, PYTHONPATH),
runs one query end to end, and changes nothing.
"""
from __future__ import annotations

import collections
import os
import sys
import time

#: (name -> [total, self, calls]); `_STACK` holds the exclusive-time frames.
T = collections.defaultdict(lambda: [0.0, 0.0, 0])
_STACK = []


def _timed(name, fn):
    def call(*a, **k):
        t0 = time.perf_counter()
        _STACK.append(0.0)                      # child time accumulates here
        try:
            return fn(*a, **k)
        finally:
            dt = time.perf_counter() - t0
            child = _STACK.pop()
            row = T[name]
            row[0] += dt
            row[1] += dt - child
            row[2] += 1
            if _STACK:
                _STACK[-1] += dt
    return call


def patch(obj, name, label=None):
    """Wrap `obj.name` in place. Returns True if it was there to wrap."""
    fn = getattr(obj, name, None)
    if fn is None:
        return False
    setattr(obj, name, _timed(label or name, fn))
    return True


def table(total):
    print(f"\n  {'stage':<34}{'self':>9}{'total':>9}{'calls':>9}   share")
    print("  " + "-" * 72)
    for k in sorted(T, key=lambda k: -T[k][1]):
        tot, own, n = T[k]
        if own < 0.005 and tot < 0.02:
            continue
        print(f"  {k:<34}{own:8.2f}s{tot:8.2f}s{n:9,}   "
              f"{own / max(total, 1e-9) * 100:5.1f}%")
    print("  " + "-" * 72)
    acc = sum(v[1] for v in T.values())
    print(f"  {'measured':<34}{acc:8.2f}s")
    print(f"  {'wall clock':<34}{total:8.2f}s")
    print(f"  {'unattributed':<34}{total - acc:8.2f}s"
          f"   (imports, io, everything unwrapped)\n")


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("RIG_ROOT")
    if not root or not os.path.isdir(root):
        raise SystemExit("usage: profile_stages.py <corpus-root> [\"report\"]")
    root = os.path.abspath(root)
    os.environ.setdefault("RIG_ROOT", root)

    sym = (sys.argv[2] if len(sys.argv) > 2 else
           "the retry never fires after the connection times out and the "
           "socket is closed while a request is still in flight")

    import filesel                                        # noqa: E402
    import c2e_web as W                                   # noqa: E402
    import linker                                         # noqa: E402
    import rust_compose, rust_web                         # noqa: E402
    import web_locator as WL                              # noqa: E402

    #: THE CORPUS PASSES. Everything here is O(codebase) and is a Rust
    #: candidate; everything not here is O(query) and is not.
    for m in ("derive_bridge", "scope_idents", "land_struct", "land_english",
              "compose", "scope_of", "hop_contains", "bridge", "pieces_of",
              "oddity_parts", "idf", "func_of", "split_ident"):
        patch(W.Web, m, "Web." + m)
    patch(W, "line_tokens", "tokenise (line_tokens)")
    patch(filesel, "walk_source", "filesel.walk_source")
    patch(linker, "build", "linker.build")
    patch(linker.Linker, "__init__", "Linker.__init__ (index defs)")
    patch(linker.Linker, "vocab", "Linker.vocab")
    patch(rust_compose, "build_index", "rust index BUILD (emit.py + crate)")
    patch(rust_compose, "compose", "rust query (c2e_index query)")
    patch(rust_web, "open_web", "rust index open (mmap)")
    try:
        import tsgraph
        patch(tsgraph, "declared_in", "tree-sitter declared_in")
    except Exception:                                     # noqa: BLE001
        pass
    try:
        import prose
        patch(prose, "build", "prose.build")
    except Exception:                                     # noqa: BLE001
        pass
    try:
        import meaning
        patch(meaning, "build_cached", "meaning.build_cached")
        patch(meaning, "build_walk_cached", "meaning.build_walk_cached")
    except Exception:                                     # noqa: BLE001
        pass

    #: `rig` PATCHES `Web` AT IMPORT, so it has to be imported AFTER the
    #: wrappers -- otherwise its versions replace them and the seam, the
    #: oddity and the ConceptNet landing all disappear from the table.
    import rig, best_cn                                   # noqa: E402
    for m in ("land_english", "land_struct", "oddity", "bridge", "compose"):
        patch(W.Web, m, "rig." + m + " (wrapper)")
    patch(rig, "build_seam", "rig.build_seam")
    patch(rig, "_net", "conceptnet map/build")

    rig.STATE.clear()
    rig.STATE.update(best_cn.BEST)

    print(f"\n  corpus  {root}")
    print(f"  report  {sym[:66]}...")

    t0 = time.perf_counter()
    WL.candidate_functions(root, sym)
    wall = time.perf_counter() - t0
    table(wall)


if __name__ == "__main__":
    main()
