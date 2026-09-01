"""
evidence_tree.py -- COLLECT (deterministic, language-agnostic) -> a pruned,
ranked DATA TREE that a single analyzer agent reasons over.

The bug finder's failure mode was N blind per-file agents each GUESSING bugs
(spray -> 59 junk candidates -> a rate-limit storm). This flips it: cheap local
tools COLLECT FACTS (never verdicts) into one normalized tree; the tree is
RANKED to the bug report and GARBAGE-RIPPED down to a token budget; then one
brain analyzes the whole thing at once (so cross-file bugs are tractable and
there is no spray).

Language-agnostic by construction: every collector is text/tree-based (works on
the 80+ tree-sitter langs and anything ripgrep can read), so a missing toolchain
just means a thinner tree, never blindness.

Tiers (each optional -- absent tools simply contribute fewer facts):
  structure  defs + includes/imports        (regex, + repo_graph if available)
  text       risky patterns + report hits   (regex over content)
  build      Makefile/CMake/setup.py facts   (the wiring OUTSIDE the source)

Public API:
  build_evidence_tree(root, task, ...) -> dict          # the pruned tree
  render_compact(tree) -> str                           # token-bounded text
"""
from __future__ import annotations

import os
import re
from typing import Dict, List, Tuple

try:
    from memory.logger import get_logger
    logger = get_logger(__name__)
except Exception:                                    # standalone-testable
    import logging
    logger = logging.getLogger("evidence_tree")

_SKIP_DIRS = {"__pycache__", ".git", ".venv", "venv", "node_modules", ".aeve",
              ".pytest_cache", "dist", "build", ".mypy_cache", ".idea", ".tox",
              "site-packages", "vendor", "third_party", "third-party", "thirdparty",
              "deps", "_deps", ".deps", "external", "externals", "extern",
              "subprojects", "bundled"}
_SRC_EXT = {".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java", ".c",
            ".h", ".cpp", ".hpp", ".cc", ".cxx", ".hh", ".rb", ".php", ".cs",
            ".swift", ".kt", ".scala", ".lua", ".m", ".mm", ".zig"}
_BUILD_FILES = {"setup.py", "setup.cfg", "pyproject.toml", "makefile", "cmakelists.txt",
                "cargo.toml", "package.json", "meson.build", "build.gradle",
                "binding.gyp", "configure.ac", "config.h.in"}
_ENTRY = {"main", "__main__", "cli", "app", "server", "index", "core", "run"}

# --------------------------------------------------------------------------- #
# task understanding: report words + a small UNIVERSAL symptom lexicon so the
# ranking generalises past any one project.
# --------------------------------------------------------------------------- #
_STOP = set("the a an is are was were be been being to of in on for and or but if "
            "then else when while do does did done my your it its this that these "
            "those with without into out up down at by from as so not no can cant "
            "cannot will wont just also very really even still get got getting i im "
            "you he she they we me us them there here what which who how why all any "
            "some more most other new old good bad broken completely totally".split())
#: symptom phrase -> code-relevant terms to hunt for. Universal, not per-project.
_SYMPTOMS = [
    (r"install|compil|build|setup|link|flag|option", "build",
     ["compile", "flag", "-f", "setup", "extension", "include", "link", "std", "arg"]),
    (r"memory|ram|leak|eats?|freeze", "memory",
     ["malloc", "calloc", "realloc", "free", "alloc", "new", "delete", "leak", "retain"]),
    (r"crash|clos|forcefully|segfault|abort|kill|die", "crash",
     ["null", "assert", "abort", "segfault", "->", "deref", "Py_None"]),
    (r"format|pretty|indent|spaces|sort", "format",
     ["indent", "format", "sprintf", "printf", "sort", "encode", "pretty", "%"]),
    (r"garbage|alien|weird|symbol|junk|end of|extra", "encoding",
     ["null", "terminat", "\\0", "buffer", "len", "size", "utf", "encode", "append"]),
    (r"vanish|empty|nothing|disappear|missing|silent", "control-flow",
     ["return", "null", "NULL", "None", "empty", "break", "continue", "0"]),
    (r"brace|curly|bracket|object|dict|key", "parse-object",
     ["{", "}", "object", "dict", "key", "decodeObject", "parse", "brace"]),
    (r"error|invalid|wrong|reject", "validation",
     ["error", "raise", "invalid", "throw", "except", "check", "valid"]),
]
#: risky call patterns worth flagging as hotspots, by language family.
_RISKY_C = [
    (re.compile(r"\b(malloc|calloc|realloc|alloca)\b"), "alloc"),
    (re.compile(r"\bfree\b"), "free"),
    (re.compile(r"\b(memcpy|memmove|memset|strcpy|strncpy|strcat|sprintf|vsprintf|gets)\b"), "unsafe-mem"),
    (re.compile(r"\bPy_X?(INCREF|DECREF)\b|\bPy_RETURN_\w+"), "refcount"),
    (re.compile(r"\b(sprintf|snprintf|printf)\b.*%[0-9.\-l]*[sdxfcu]"), "format"),
    (re.compile(r"\breturn\s+NULL\b|\bgoto\b"), "control"),
]
_RISKY_ANY = [
    (re.compile(r"\b(TODO|FIXME|XXX|HACK)\b"), "todo"),
]


def _lang(rel: str) -> str:
    e = os.path.splitext(rel)[1].lower()
    if e in (".c", ".h", ".cc", ".cpp", ".hpp", ".hh", ".cxx", ".m", ".mm"):
        return "c/c++"
    return {".py": "python", ".js": "js", ".ts": "ts", ".go": "go", ".rs": "rust",
            ".java": "java", ".rb": "ruby", ".php": "php"}.get(e, e.lstrip("."))


def _collect_files(root: str, max_bytes: int = 300_000) -> Dict[str, str]:
    out: Dict[str, str] = {}
    root = os.path.abspath(root)
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in _SKIP_DIRS]
        for f in fns:
            low = f.lower()
            keep = (os.path.splitext(f)[1].lower() in _SRC_EXT) or (low in _BUILD_FILES)
            if not keep:
                continue
            p = os.path.join(dp, f)
            try:
                if os.path.getsize(p) > max_bytes:
                    continue
                with open(p, "r", encoding="utf-8", errors="replace") as fh:
                    out[os.path.relpath(p, root).replace("\\", "/")] = fh.read()
            except Exception:
                continue
    return out


def _keywords(task: str) -> Tuple[List[str], List[str]]:
    """(report_keywords, symptom_terms). report_keywords: salient words from the
    report; symptom_terms: universal code terms implied by the symptoms."""
    t = (task or "").lower()
    words = [w for w in re.findall(r"[a-z_][a-z0-9_]{2,}", t) if w not in _STOP]
    # keep distinctive words (dedupe, drop the most generic)
    seen, kw = set(), []
    for w in words:
        if w not in seen:
            seen.add(w); kw.append(w)
    terms, tags = [], []
    for pat, tag, expand in _SYMPTOMS:
        if re.search(pat, t):
            tags.append(tag)
            terms.extend(expand)
    # keep only meaningful terms for keyword-hotspot matching (drop punctuation /
    # 1-2 char tokens that would match everything).
    terms = [x for x in set(terms) if len(x) >= 3 and re.search(r"[a-z]", x.lower())]
    return kw[:24], sorted(terms)


def _defs_and_includes(rel: str, src: str) -> Tuple[List[Tuple[int, str]], List[str]]:
    """Rough, language-agnostic outline via regex: function/class defs + includes/
    imports. (repo_graph can enrich this, but regex keeps it portable and works
    when the graph can't parse a file.)"""
    lang = _lang(rel)
    defs: List[Tuple[int, str]] = []
    incs: List[str] = []
    lines = src.splitlines()
    for i, ln in enumerate(lines, 1):
        s = ln.strip()
        m = re.match(r'#\s*include\s*[<"]([^>"]+)[>"]', s)
        if m:
            incs.append(m.group(1)); continue
        m = re.match(r'(?:from\s+([.\w]+)\s+import|import\s+([.\w]+))', s)
        if m:
            incs.append((m.group(1) or m.group(2))); continue
        if lang == "python":
            m = re.match(r'(?:async\s+)?def\s+(\w+)\s*\(|class\s+(\w+)', s)
            if m:
                defs.append((i, (m.group(1) or m.group(2))))
        else:
            # C/C++/Java/JS-ish function definition heuristic: a type/qualifier,
            # a name, an arg list, and an opening brace on the line or next.
            m = re.match(r'^[A-Za-z_][\w\s\*&:<>,]*?\b(\w+)\s*\([^;]*\)\s*\{?\s*$', ln)
            if m and s and not s.startswith(("//", "/*", "*", "#", "return", "if",
                                             "for", "while", "switch", "else")):
                defs.append((i, m.group(1)))
    return defs, incs


def _hotspots(rel: str, src: str, kw: List[str], terms: List[str]
              ) -> List[Tuple[int, str, str]]:
    """(line, tag, snippet) for lines matching a risky pattern OR a report term.
    This is the 'why this file might matter' evidence -- not a verdict."""
    lang = _lang(rel)
    risky = (_RISKY_C if lang == "c/c++" else []) + _RISKY_ANY
    hset = set(k.lower() for k in kw + terms if len(k) >= 3)
    out: List[Tuple[int, str, str]] = []
    for i, ln in enumerate(src.splitlines(), 1):
        low = ln.lower()
        tag = None
        for pat, t in risky:
            if pat.search(ln):
                tag = t; break
        if tag is None:
            hit = next((k for k in hset if k in low), None)
            if hit:
                tag = f"kw:{hit}"
        if tag:
            out.append((i, tag, ln.strip()[:90]))
    return out


def _build_facts(files: Dict[str, str]) -> Dict:
    facts = {"files": [], "flags": [], "sources": [], "notes": []}
    for rel, src in files.items():
        base = os.path.basename(rel).lower()
        if base not in _BUILD_FILES:
            continue
        facts["files"].append(rel)
        # compiler flags / args
        for m in re.finditer(r'extra_compile_args\s*=\s*\[([^\]]*)\]', src):
            facts["flags"] += re.findall(r'["\']([^"\']+)["\']', m.group(1))
        facts["flags"] += re.findall(r'["\'](-[A-Za-z][\w\-\+=]*)["\']', src)
        # sources listed in an Extension / build
        for m in re.finditer(r'sources\s*=\s*\[([^\]]*)\]', src):
            facts["sources"] += re.findall(r'["\']([^"\']+\.(?:c|cc|cpp|cxx))["\']',
                                           m.group(1))
        # a couple of universal smells in build files
        if base == "setup.py" and ("Extension(" in src or "ext_modules" in src):
            facts["notes"].append(f"{rel}: builds a C/C++ extension (ext_modules)")
    facts["flags"] = sorted(set(facts["flags"]))[:20]
    facts["sources"] = sorted(set(facts["sources"]))[:20]
    return facts


def _role(rel: str) -> str:
    low = rel.lower()
    base = os.path.splitext(os.path.basename(low))[0]
    if os.path.basename(low) in _BUILD_FILES:
        return "build"
    if "test" in low or "bench" in low or "example" in low:
        return "test"
    if base in _ENTRY:
        return "entry"
    return "core"


def build_evidence_tree(root: str, task: str, *, max_files: int = 12,
                        max_defs: int = 14, max_hotspots: int = 10) -> Dict:
    """COLLECT + RANK + PRUNE. Deterministic, no model calls."""
    root = os.path.abspath(root)
    files = _collect_files(root)
    kw, terms = _keywords(task)
    build = _build_facts(files)
    build_sources = {os.path.basename(s).lower() for s in build["sources"]}

    scored = []
    for rel, src in files.items():
        role = _role(rel)
        defs, incs = _defs_and_includes(rel, src)
        hots = _hotspots(rel, src, kw, terms)
        # RELEVANCE: report/term hits + risky hotspots + role + named-in-task +
        # listed as a build source. This is what the pruning keeps.
        base = os.path.splitext(os.path.basename(rel))[0].lower()
        # DISTINCT terms hit (not raw count) so a big test file that mentions
        # every keyword can't outrank the actual source; risky hotspots capped.
        distinct_terms = len({h[1] for h in hots if h[1].startswith("kw:")})
        risky_hits = min(len([h for h in hots if not h[1].startswith("kw:")]), 12)
        score = distinct_terms * 3.0 + risky_hits * 1.5
        # ROLE dominates: the bug lives in the source/build, not the tests.
        score += {"core": 6, "entry": 7, "build": 7, "test": -25}.get(role, 0)
        if base in (task or "").lower():
            score += 4
        if os.path.basename(rel).lower() in build_sources:
            score += 6
        scored.append((score, rel, role, _lang(rel), defs, incs, hots))

    scored.sort(key=lambda x: -x[0])
    # tests are not fix targets for a code/build repair -- exclude them unless the
    # task is actually about tests.
    want_tests = bool(re.search(r"\btest|unit test|pytest|coverage\b",
                                (task or "").lower()))
    # always keep build files; fill the rest by score
    kept, seen = [], set()
    for s in scored:
        if s[2] == "build" and s[1] not in seen:
            kept.append(s); seen.add(s[1])
    for s in scored:
        if len(kept) >= max_files:
            break
        if s[2] == "test" and not want_tests:
            continue
        if s[1] not in seen and s[0] > 0:
            kept.append(s); seen.add(s[1])

    out_files = []
    for score, rel, role, lang, defs, incs, hots in kept:
        # PRUNE per-file: keep the MOST bug-relevant hotspots first. Real memory
        # ops (alloc/free/unsafe-mem/refcount) rank above the flood of gotos, and
        # a single tag can't eat every slot (diversify), so the evidence is sharp.
        _pri = {"alloc": 0, "free": 0, "unsafe-mem": 0, "refcount": 1,
                "format": 1, "control": 3, "todo": 2}
        def _hrank(h):
            tag = h[1]
            return (_pri.get(tag, 2 if tag.startswith("kw:") else 3), h[0])
        _by_tag: Dict[str, int] = {}
        hots_sorted = []
        for h in sorted(hots, key=_hrank):
            if _by_tag.get(h[1], 0) >= 4:      # no single tag dominates
                continue
            _by_tag[h[1]] = _by_tag.get(h[1], 0) + 1
            hots_sorted.append(h)
            if len(hots_sorted) >= max_hotspots:
                break
        out_files.append({
            "path": rel, "lang": lang, "role": role, "relevance": round(score, 1),
            "includes": sorted(set(incs))[:12],
            "defs": [f"{n} (L{ln})" for ln, n in defs[:max_defs]],
            "hotspots": [{"line": ln, "tag": tag, "code": code}
                         for ln, tag, code in hots_sorted],
        })

    return {
        "task_keywords": kw,
        "symptom_terms": terms,
        "build": build,
        "files": out_files,
        "coverage": (f"{len(out_files)} file(s) kept of {len(files)} scanned; "
                     f"vendored deps and low-signal files pruned."),
    }


def render_compact(tree: Dict, max_chars: int = 9000) -> str:
    """Token-bounded text for the analyzer. Garbage already ripped by the tree
    build; this just serialises tightly and hard-stops at the char budget."""
    L = []
    L.append("# EVIDENCE TREE (deterministic collectors; ranked, pruned)")
    L.append(f"symptom-terms: {', '.join(tree.get('symptom_terms', []))}")
    b = tree.get("build", {})
    if b.get("files"):
        L.append(f"\n## BUILD  ({', '.join(b['files'])})")
        if b.get("flags"):
            L.append(f"  compiler flags: {', '.join(b['flags'])}")
        if b.get("sources"):
            L.append(f"  built sources: {', '.join(b['sources'])}")
        for n in b.get("notes", []):
            L.append(f"  note: {n}")
    L.append(f"\n## FILES ({tree.get('coverage','')})")
    for f in tree.get("files", []):
        if f["role"] == "build":
            continue
        L.append(f"\n### {f['path']}  [{f['lang']}·{f['role']}·rel {f['relevance']}]")
        if f["includes"]:
            L.append(f"  includes: {', '.join(f['includes'])}")
        if f["defs"]:
            L.append(f"  defs: {', '.join(f['defs'])}")
        for h in f["hotspots"]:
            L.append(f"  L{h['line']} [{h['tag']}] {h['code']}")
    out = "\n".join(L)
    if len(out) > max_chars:
        out = out[:max_chars] + "\n…[tree truncated to token budget]"
    return out
