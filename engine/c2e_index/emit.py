"""Walk a corpus, tokenise one file at a time, stream records to stdout.

THE POINT IS WHAT IS NOT HELD. The Python index accumulated `lines`, `post`
and `lindex` as it walked, so peak memory was the whole corpus: 2,621 MB for
751 files, and an OOM kill at 6 GB with Chromium's 23,024 files 90% done.
Here a file is read, tokenised, written and dropped.

Tokenisation is still `c2e_web.line_tokens`, and `declared_in` is still
tree-sitter -- that is what makes this work on 366 languages, and it is
precisely what must NOT be reimplemented in a hand-rolled lexer.

    python3 emit.py <root> [--jobs N] | c2e_index build <out.bin>

PARALLELISM. Reading, tokenising and parsing a file is independent of every
other file, and `declared_in` dominates: measured on cc/, 8.95 s of parsing
against 1.48 s of tokenising and 0.01 s of everything else. So the work is
handed to a process pool -- processes, not threads, because the GIL makes
threads worthless for this.

WORKER COUNT IS DERIVED, NOT GUESSED. Each worker holds the interpreter, the
grammars, and `tsgraph`'s 64-entry parse-tree cache, which on large C++ files
alone reached 165 MB. So a worker is budgeted at 256 MB and the pool is capped
by what the machine can actually spare -- oversubscribing memory here does not
slow the run down, it kills it, which is the failure this project already hit
twice at 6 GB.
"""
import os
import sys

US = "\x01"
_WORKER_MB = 256          #: interpreter + grammars + the 64-tree cache


def _avail_mb():
    """Free memory, or None when it cannot be determined."""
    try:                                                    # Linux
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except OSError:
        pass
    try:                                                    # Windows
        import ctypes

        class _MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        st = _MS()
        st.dwLength = ctypes.sizeof(_MS)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return int(st.ullAvailPhys) // (1024 * 1024)
    except Exception:                                          # noqa: BLE001
        pass
    return None


def jobs_for(n_files, want=0):
    """How many workers this machine can afford.

    `want` (from --jobs or AEVE_EMIT_JOBS) overrides everything, because a
    caller who knows their box beats any heuristic. Otherwise: never more
    workers than CPUs, never more than the free memory divides into, never
    more than there is work for, and never zero.
    """
    if want:
        return max(1, int(want))
    cpus = os.cpu_count() or 1
    n = cpus
    mb = _avail_mb()
    if mb:
        #: Leave a quarter of what is free alone. The number that matters is
        #: not "can this fit" but "can this fit beside whatever else is
        #: running", and the answer to the second is what keeps the machine
        #: usable while a large corpus indexes.
        n = min(n, max(1, int(mb * 0.75) // _WORKER_MB))
    #: A pool costs a process spawn each; below a few hundred files the spawn
    #: is most of the runtime.
    if n_files < 64:
        return 1
    return max(1, min(n, (n_files + 31) // 32))


_C2E = None


def _init(engine, lang_files):
    """Per-worker setup: import the engine, then rebuild the CORPUS UNION.

    THE UNION IS NOT OPTIONAL AND IT IS NOT INHERITED. `KEYWORD`, `PUNCT`,
    `SWAPPABLE` and `OMITTABLE` are module-level sets that `Web.build` grows as
    it meets each new language, and `tok_class` and the context tables are
    decided against them. A worker that has only seen Rust files classifies a
    Java keyword as an identifier -- so every worker replays the union over one
    representative file per language BEFORE it tokenises anything, and the
    result is identical whatever order the files are handed out in.
    """
    global _C2E
    for p in (engine, os.path.dirname(engine)):
        if p and p not in sys.path:
            sys.path.insert(0, p)
    import c2e_web
    _C2E = c2e_web
    for f in lang_files:
        try:
            r = c2e_web._rules_for(f)
            c2e_web.KEYWORD.update(r.KEYWORD)
            c2e_web.PUNCT.update(r.PUNCT)
            c2e_web.SWAPPABLE.update(r.SWAPPABLE)
            c2e_web.OMITTABLE.update(r.OMITTABLE)
            c2e_web.Web.STRUCTURE = tuple(sorted(
                set(c2e_web.Web.STRUCTURE) | r.KEYWORD | r.SWAPPABLE))
        except Exception:                                      # noqa: BLE001
            continue


def _one(f):
    """-> (records, tokens seen, whole pairs) for one file, or None."""
    c2e_web = _C2E
    try:
        raw = open(f, encoding="utf-8", errors="replace").read()
    except Exception:                                          # noqa: BLE001
        return None
    try:
        seqs = [tuple(c2e_web.line_tokens(t, f))
                for t in c2e_web._strip(raw).splitlines()]
    except Exception:                                          # noqa: BLE001
        return None
    out = ["F\t" + f.replace("\t", " ")]
    try:
        rel = os.path.relpath(f).replace(os.sep, "/")
    except ValueError:
        rel = f.replace(os.sep, "/")
    pw = set()
    for seg in os.path.splitext(rel)[0].split("/"):
        pw |= set(c2e_web.split_ident(seg))
        if len(seg) > 2:
            pw.add(seg.lower())
    sw = set(pw)
    for seq in seqs:
        if len(seq) > 1 and seq[0] in ("class", "def"):
            sw |= set(c2e_web.split_ident(seq[1])) | {seq[1]}
    out += ["P\t" + w for w in sorted(pw)]
    out += ["S\t" + w for w in sorted(sw)]
    try:
        for cont, kids in (c2e_web.declared_in(raw, f) or {}).items():
            if kids:
                out.append("D\t%s\t%s" % (cont, US.join(sorted(kids))))
    except Exception:                                          # noqa: BLE001
        pass

    #: RESET PER FILE, as `Web.build` does. The same lowercased token can be
    #: spelled `TearDown` in one file and `teardown` in another, and only the
    #: first carries a `.orig` that splits.
    split_done, whole = set(), []
    toks = set()
    for li, seq in enumerate(seqs):
        if not seq:
            continue
        for t in seq:
            if t and t[0].isalpha() and t not in split_done:
                split_done.add(t)
                for pcs in c2e_web.split_ident(getattr(t, "orig", t)):
                    if pcs != t:
                        whole.append((pcs, str(t)))
        enc = []
        for t in seq:
            if isinstance(t, c2e_web.SPiece):
                enc.append("1" + t)
            elif isinstance(t, c2e_web.CapKw):
                enc.append("2" + t)
            elif isinstance(t, c2e_web.NumTok):
                enc.append("3" + t + "\x02" + str(t.val))
            else:
                enc.append("0" + t)
        out.append("L\t%d\t%s" % (li, US.join(enc)))
        toks.update(map(str, seq))
    return "\n".join(out) + "\n", toks, whole


def main(root, engine=None, want_jobs=0):
    eng = engine or os.environ.get("AEVE_ENGINE") or os.path.dirname(
        os.path.abspath(__file__))
    for p in (eng, os.path.dirname(eng)):
        if p and p not in sys.path:
            sys.path.insert(0, p)
    import c2e_web
    import filesel

    files = filesel.walk_source(root, skip_tests=True, verbose=False)
    #: ONE REPRESENTATIVE FILE PER LANGUAGE, decided in the parent. Cheap --
    #: measured 0.01 s for 751 files -- and it is what lets every worker build
    #: the same union without every worker reading the whole corpus.
    lang_files, seen_lang = [], set()
    for f in files:
        try:
            lang = c2e_web._rules_for(f).lang
        except Exception:                                      # noqa: BLE001
            continue
        if lang not in seen_lang:
            seen_lang.add(lang)
            lang_files.append(f)

    #: THE PARENT UNIONS TOO. The `W` records -- class, weight, swappable,
    #: omittable -- are written HERE, from the parent's view of the sets, and
    #: in the pooled path only the workers ever ran `_init`. The parent's sets
    #: stayed at their base values, so `,` `is` `|` were not marked swappable
    #: and the parallel stream differed from the serial one in exactly the way
    #: that is invisible until you diff them.
    _init(eng, lang_files)

    jobs = jobs_for(len(files), want_jobs)
    sys.stderr.write("  %d files, %d languages, %d worker%s\n"
                     % (len(files), len(lang_files), jobs,
                        "" if jobs == 1 else "s"))
    sys.stderr.flush()

    out = sys.stdout
    seen_tokens, whole_all, n_lines = set(), [], 0

    def consume(res, i, total):
        nonlocal n_lines
        if not res:
            return
        recs, toks, whole = res
        out.write(recs)
        seen_tokens.update(toks)
        whole_all.extend(whole)
        n_lines += recs.count("\nL\t") + recs.startswith("L\t")
        if (i + 1) % 2000 == 0:
            sys.stderr.write("    %d/%d files\n" % (i + 1, total))
            sys.stderr.flush()

    if jobs == 1:
        _init(eng, lang_files)
        for i, f in enumerate(files):
            consume(_one(f), i, len(files))
    else:
        import multiprocessing as mp
        #: ORDERED. `imap` keeps results in submission order, so the record
        #: stream -- and therefore every file index in the built index -- is
        #: identical to the single-worker run. An unordered pool would produce
        #: a correct but differently-numbered index on every run.
        ctx = mp.get_context("spawn")
        with ctx.Pool(jobs, initializer=_init, initargs=(eng, lang_files)) as pool:
            for i, res in enumerate(pool.imap(_one, files, chunksize=8)):
                consume(res, i, len(files))

    _CLS = {"punct": 0, "short": 1, "lit": 2, "keyword": 3, "ident": 4, "op": 5}
    for t in sorted(seen_tokens):
        try:
            c = _CLS.get(c2e_web.tok_class(t), 4)
            w = float(c2e_web.tok_weight(t))
        except Exception:                                      # noqa: BLE001
            c, w = 4, 1.0
        sw = 1 if t in c2e_web.SWAPPABLE else 0
        om = 1 if t in c2e_web.OMITTABLE else 0
        out.write("W\t%s\t%d\t%.17g\t%d\t%d\n" % (t, c, w, sw, om))
    for pcs, t in whole_all:
        out.write("H\t%s\t%s\n" % (pcs, t))
    sys.stderr.write("  emitted %d files, %d lines, %d tokens\n"
                     % (len(files), n_lines, len(seen_tokens)))


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a:
        sys.stderr.write("usage: emit.py <root> [--jobs N]\n")
        raise SystemExit(2)
    j = 0
    if "--jobs" in a:
        i = a.index("--jobs")
        j = int(a[i + 1])
        del a[i:i + 2]
    j = j or int(os.environ.get("AEVE_EMIT_JOBS", "0") or 0)
    main(a[0], os.environ.get("AEVE_ENGINE"), j)
