"""Which files are part of a codebase, and which are debris beside it.

TWO SEPARATE MISTAKES THIS FIXES.

  1  `walk_python` collects `.py` and nothing else, while `polyglot_func_map`
     indexes eighteen languages through tree-sitter. So a C++ bug in a repo the
     indexer fully understands is not merely ranked badly -- the file never
     enters the corpus and no stage downstream can reach it. The extension set
     is therefore READ OFF the polyglot map rather than typed here, so the two
     cannot drift: whatever the indexer can parse, the walker can collect.

  2  Nothing filtered debris. A `.bak` left by an editor, a `.orig` from a
     merge, a vendored copy of a dependency -- none can contain the bug being
     reported, all cost tokens, and all dilute the pool. Worse, a backup sits
     next to the file it copies, so a corpus full of `x.py` / `x.py.bak` pairs
     hands a model a signal that has nothing to do with the report.

THE REPO'S OWN ANSWER COMES FIRST. `.gitignore` is the project stating which
paths are not source, in its own words, and it is read before any list of ours.
The built-in list is only for what git does not track as ignored but is still
not source -- backups above all, which people rarely gitignore.

NOTHING IS SILENT AND NOTHING IS FINAL. `include` overrides every rule, for the
case where the thing being investigated IS the generated file or the vendored
copy, and `stats()` says what was dropped and why.
"""
from __future__ import annotations

import fnmatch
import os
import re

#: Debris, not source. Patterns match a BASENAME unless they contain a slash.
DEFAULT_IGNORE = (
    "*.bak", "*.orig", "*.rej", "*.swp", "*~", "*.tmp", "*.old", "*.save",
    "*.pyc", "*.pyo", "*.class", "*.o", "*.obj", "*.so", "*.dll", "*.dylib",
    "*.min.js", "*.min.css", "*.map", "*.lock",
    "*_pb2.py", "*_pb2_grpc.py",          # generated stubs
)

#: Directories that are never a project's own source.
DEFAULT_IGNORE_DIRS = (
    ".git", ".hg", ".svn", "__pycache__", ".venv", "venv", "env",
    "node_modules", "bower_components", "vendor", "third_party", "thirdparty",
    "build", "dist", "out", "target", ".tox", ".nox", ".mypy_cache",
    ".pytest_cache", ".ruff_cache", ".idea", ".vscode", ".aeve", ".l2d",
    "site-packages", "eggs", ".eggs", "htmlcov", ".coverage",
)

_RESERVED = frozenset({"con", "prn", "aux", "nul"}
                      | {f"com{i}" for i in range(1, 10)}
                      | {f"lpt{i}" for i in range(1, 10)})


def source_exts():
    """Every extension the indexer can actually parse, asked of the indexer.

    Typing a second list here is how the walker and the index drift apart, and
    the failure is silent: the file is collected, indexed as one flat blob, and
    quietly ranked as if it had no functions in it.
    """
    #: ASK THE GRAMMAR TABLE, NOT A REGEX OVER SOURCE CODE.
    #:
    #: This used to scrape `polyglot_func_map`'s own text for quoted
    #: extensions, which drifts the moment that function is refactored and
    #: cannot see the derived extension map at all. `tsgraph._extmap()` is the
    #: engine's real answer to "can I parse this": pygments' extension lists
    #: intersected with the grammars the language pack ships. On a Rust +
    #: TypeScript + Svelte + HTML project the old path collected 140 of 228
    #: source files and silently dropped every `.svelte`, `.html`, `.css`,
    #: `.toml` and `.json` -- files that cannot be ranked because they were
    #: never in the corpus.
    try:
        import tsgraph
        got = set(tsgraph._extmap())
        if got:
            return got
    except Exception:                                          # noqa: BLE001
        pass
    try:
        import c2e_web
        import inspect
        src = inspect.getsource(c2e_web.polyglot_func_map)
        got = set(re.findall(r"'(\.[a-z0-9]+)'\s*:", src))
        if got:
            return got
    except Exception:                                          # noqa: BLE001
        pass
    return {".py"}


class Selector:
    """`keep(path)` -> bool, plus a record of what was dropped and why."""

    #: The same test-path rule `code2english` uses, kept here so the two
    #: cannot disagree about what a test file is.
    #: THREE FAMILIES, because naming a test file is a per-ecosystem habit
    #: and only the habits are enumerable -- the paths are not.
    #:   a directory that is the test tree      tests/  testing/  __tests__/
    #:   a PREFIX on the stem                   test_foo.py  conftest.py
    #:   a SUFFIX on the stem                   foo_test.go  foo_unittest.cc
    #:                                          foo.spec.ts  FooTest.java
    #: Only the suffix family was missing, and it is the one C++, Go, Java,
    #: JS and Ruby all use. Chromium's 4,645 `*_unittest.cc` files sailed
    #: through and took 12 of the top 15 slots on a scroll report -- a
    #: ranking of the test suite, not of the code.
    TEST_RE = re.compile(
        r"(^|[\\/])(tests?|testing|specs?|__tests__|testdata|test_data)([\\/]|$)"
        r"|(^|[\\/])(test_|conftest)"
        r"|[._-](tests?|specs?|unittests?|browsertests?|perftests?|benchmarks?)([._-]|\.)"
        r"|(?-i:[a-z0-9](?:Tests?|Specs?)\.)",
        re.IGNORECASE)

    def __init__(self, root, exts=None, ignore=(), include=(),
                 use_gitignore=True, skip_tests=False):
        self.root = os.path.abspath(root)
        self.exts = {e.lower() for e in (exts or source_exts())}
        self.ignore = tuple(ignore) + DEFAULT_IGNORE
        self.include = tuple(include)
        self.git = _gitignore(self.root) if use_gitignore else []
        self.vendored = () if os.environ.get("AEVE_KEEP_VENDORED") == "1" \
            else tuple(sorted(vendored_roots(self.root)))
        self.skip_tests = skip_tests
        self.dropped = {}

    def _rel(self, path):
        return os.path.relpath(path, self.root).replace(os.sep, "/")

    def _forced(self, rel, base):
        return any(fnmatch.fnmatch(base, p) or fnmatch.fnmatch(rel, p)
                   for p in self.include)

    def keep(self, path):
        rel, base = self._rel(path), os.path.basename(path)
        #: THE OVERRIDE IS CHECKED FIRST AND WINS OUTRIGHT. If someone is
        #: investigating the generated file, no rule below may hide it.
        if self._forced(rel, base):
            return True
        why = None
        if os.path.splitext(base)[0].lower() in _RESERVED:
            why = "reserved device name"          # `nul` opens a DEVICE on Windows
        elif os.path.splitext(base)[1].lower() not in self.exts:
            why = "not a source extension"
        elif any(fnmatch.fnmatch(base, p) or fnmatch.fnmatch(rel, p)
                 for p in self.ignore):
            why = "debris"
        elif any(p.search(rel) for p in self.git):
            why = "gitignored"
        elif any(rel == v or rel.startswith(v + "/") for v in self.vendored):
            why = "vendored (has its own licence)"
        elif self.skip_tests and self.TEST_RE.search(rel):
            #: A RECALL TRADE, not a sound filter -- a bug can live in a
            #: fixture. Kept because `walk_python` made it and this must be a
            #: drop-in, and because `include` can always put one back.
            why = "test file"
        if why:
            self.dropped[rel] = why
            return False
        return True

    def walk(self):
        out = []
        for dp, dns, fns in os.walk(self.root):
            dns[:] = [d for d in dns
                      if d not in DEFAULT_IGNORE_DIRS
                      or self._forced(self._rel(os.path.join(dp, d)), d)]
            for f in fns:
                p = os.path.join(dp, f)
                if self.keep(p):
                    out.append(p)
        return sorted(out)

    def stats(self):
        n = {}
        for why in self.dropped.values():
            n[why] = n.get(why, 0) + 1
        return n


#: A nested directory with its OWN licence is, legally, someone else's work.
#: That is the most reliable vendoring signal there is and it needs no list of
#: library names: `corpus/HarnessTest/fmt-main` and `.../algorithm-develop`
#: each ship a LICENSE, a README and a CMakeLists, and between them hold 400 of
#: a 623-file "codebase". They cannot contain a bug reported against THIS
#: project, and their vocabulary pollutes the dictionary that ranks it.
#:
#: The root's own licence is obviously not vendoring, so only nested ones count.
_LICENSE = ("LICENSE", "LICENCE", "COPYING", "LICENSE.*", "LICENCE.*",
            "COPYING.*", "LICENSE-*", "NOTICE")


def vendored_roots(root):
    """-> {relative dir: the licence file that marks it} for nested projects."""
    out = {}
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in DEFAULT_IGNORE_DIRS]
        rel = os.path.relpath(dp, root).replace(os.sep, "/")
        if rel == ".":
            continue
        #: a project inside an already-vendored project is not news
        if any(rel == v or rel.startswith(v + "/") for v in out):
            continue
        for f in fns:
            if any(fnmatch.fnmatch(f.upper(), p) for p in _LICENSE):
                out[rel] = f
                break
    return out


def _gitignore(root):
    """Every `.gitignore` under `root`, as regexes. Deliberately partial: this
    covers the shapes that actually appear (globs, directory suffixes, leading
    slash) and skips negations, which are rare and whose failure mode -- keeping
    a file we could have dropped -- is the safe one."""
    pats = []
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in (".git",)]
        if ".gitignore" not in fns:
            continue
        base = os.path.relpath(dp, root).replace(os.sep, "/")
        base = "" if base == "." else base + "/"
        try:
            lines = open(os.path.join(dp, ".gitignore"), encoding="utf-8",
                         errors="replace").read().splitlines()
        except OSError:
            continue
        for ln in lines:
            ln = ln.strip()
            if not ln or ln.startswith("#") or ln.startswith("!"):
                continue
            anchored = ln.startswith("/")
            ln = ln.lstrip("/").rstrip("/")
            if not ln:
                continue
            rx = fnmatch.translate(base + ln).replace(r"\Z", "")
            pats.append(re.compile(rx if anchored else
                                   r"(^|/)" + fnmatch.translate(ln).replace(r"\Z", "")))
    return pats


def from_env():
    """Overrides, so a run can widen or narrow without an edit.

        AEVE_INCLUDE     patterns that beat every rule below (comma separated)
        AEVE_IGNORE      extra debris patterns
        AEVE_EXTS        restrict to these extensions (".py,.cpp")
        AEVE_NO_GITIGNORE=1
    """
    g = lambda k: tuple(x.strip() for x in                       # noqa: E731
                        os.environ.get(k, "").split(",") if x.strip())
    return dict(include=g("AEVE_INCLUDE"), ignore=g("AEVE_IGNORE"),
                exts=set(g("AEVE_EXTS")) or None,
                use_gitignore=os.environ.get("AEVE_NO_GITIGNORE") != "1")


def walk_source(root, exts=None, ignore=(), include=(), use_gitignore=True,
                skip_tests=False, verbose=False):
    """Drop-in replacement for `walk_python`, minus the single-language bet."""
    if os.path.isfile(root):
        return [root]
    env = from_env()
    s = Selector(root, exts=exts or env["exts"],
                 ignore=tuple(ignore) + env["ignore"],
                 include=tuple(include) + env["include"],
                 use_gitignore=use_gitignore and env["use_gitignore"],
                 skip_tests=skip_tests)
    files = s.walk()
    if verbose:
        print(f"  files: {len(files)} kept   dropped: {s.stats()}", flush=True)
    return files
