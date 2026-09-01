"""
c2e_check — prove the Rust renderer matches the Python one, or don't use it.

A port nobody diffed is a rewrite. Two things make silent divergence expensive
here, and neither is hypothetical:

  * The embedding cache is keyed by CHUNK TEXT. One differing space means every
    cached vector misses and the whole repo re-embeds -- the 400-second stall,
    back, with no error to explain it.
  * `line` becomes the file:line a human opens. An off-by-one sends them to the
    wrong function and the tool looks like it hallucinated.

So this compares every unit both renderers produce, on real code, and reports
the first difference in each mismatching function rather than a pass/fail count.

    python c2e_check.py D:\\ha_core\\homeassistant\\components --limit 400
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import code2english as c2e  # noqa: E402


def rust_binary() -> str | None:
    here = os.path.dirname(os.path.abspath(__file__))
    for c in (os.path.join(here, "c2e_render", "target", "release", "c2e_render.exe"),
              os.path.join(here, "c2e_render", "target", "release", "c2e_render"),
              os.path.join(here, "c2e_render.exe"),
              os.path.join(here, "c2e_render")):
        if os.path.isfile(c):
            return c
    return None


def main():
    p = argparse.ArgumentParser()
    p.add_argument("root")
    p.add_argument("--limit", type=int, default=0, help="cap files, 0 = all")
    p.add_argument("--show", type=int, default=5, help="mismatches to print")
    a = p.parse_args()

    exe = rust_binary()
    if not exe:
        print("c2e_render not built. cd c2e_render && cargo build --release")
        return 1

    files = c2e.walk_python(a.root)
    if a.limit:
        files = files[:a.limit]
    print(f"{len(files)} file(s)\n")

    print("  rendering with python...", flush=True)
    t0 = time.time()
    py_units, _ = c2e.build_index(a.root, only_files=files, verbose=False,
                                  use_rust=False)   # the point is to DIFF them
    py_time = time.time() - t0
    py = {(u.file.replace("\\", "/"), u.qname): u for u in py_units}
    print(f"  python done: {len(py)} units in {py_time:.1f}s", flush=True)

    # Hand Rust the SAME file list. Pointing it at the root and filtering after
    # made it render the entire subtree -- thousands of files instead of 500,
    # buffered whole through a pipe -- while the console showed nothing.
    print("  rendering with rust...", flush=True)
    t0 = time.time()
    proc = subprocess.run(
        [exe, a.root, "--files", "-"], input="\n".join(files),
        stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    rs_time = time.time() - t0
    rs = {}
    for line in (proc.stdout or "").splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        rs[(d["file"], d["qname"])] = d
    print(f"  rust done:   {len(rs)} units in {rs_time:.1f}s", flush=True)

    print(f"\npython : {len(py):>7} units  {py_time:>6.1f}s")
    print(f"rust   : {len(rs):>7} units  {rs_time:>6.1f}s   "
          f"({py_time / max(rs_time, 1e-6):.0f}x)")

    only_py = set(py) - set(rs)
    only_rs = set(rs) - set(py)
    both = set(py) & set(rs)

    same_text = same_line = 0
    diffs = []
    for k in both:
        u, d = py[k], rs[k]
        text_ok = u.english == d["english"] and u.context == d["context"]
        line_ok = u.line == d["line"]
        same_text += text_ok
        same_line += line_ok
        if not (text_ok and line_ok) and len(diffs) < a.show:
            diffs.append((k, u, d))

    n = max(1, len(both))
    print(f"\nshared units      : {len(both)}")
    print(f"  identical text  : {same_text} ({100 * same_text / n:.2f}%)")
    print(f"  identical line  : {same_line} ({100 * same_line / n:.2f}%)")
    print(f"  only in python  : {len(only_py)}")
    print(f"  only in rust    : {len(only_rs)}")

    for k, u, d in diffs:
        print(f"\n--- {k[0]}::{k[1]}")
        if u.line != d["line"]:
            print(f"    line: python {u.line} vs rust {d['line']}")
        if u.context != d["context"]:
            print(f"    ctx : py {u.context!r}\n          rs {d['context']!r}")
        pl, rl = u.english.split("\n"), d["english"].split("\n")
        for i in range(max(len(pl), len(rl))):
            a_ = pl[i] if i < len(pl) else "<missing>"
            b_ = rl[i] if i < len(rl) else "<missing>"
            if a_ != b_:
                print(f"    line {i}: py {a_!r}\n            rs {b_!r}")
                break

    ok = same_text == len(both) and same_line == len(both) and not only_py
    print("\n" + ("MATCH — safe to use the Rust renderer"
                  if ok else
                  "DIVERGENT — do NOT switch; every diff above is a cache miss "
                  "or a wrong file:line"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
