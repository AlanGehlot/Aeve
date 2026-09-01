"""
Build / refresh the repo graph.

Change detection, cheapest test first:
  1. git  - if the repo is a git checkout and we recorded a HEAD, ask git for
            the diff since then plus anything dirty in the working tree. This
            is the only method that reports DELETIONS and RENAMES for free.
  2. stat - otherwise walk, and skip any file whose (mtime, size) matches what
            we stored. No read, no hash, no parse.
  3. hash - if stat differs, read and hash. Touching a file without changing
            its contents costs one read and nothing more.
Only files that survive all three get parsed.

Resolution is incremental too: import/inherit edges are recomputed only for
changed files, unless the FILE SET changed (something added or deleted), in
which case a previously unresolvable import might now resolve and everything
is redone.
"""
import os, sys, time, subprocess, hashlib
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from aeve_graph.store import GraphStore
from aeve_graph.extract import extract_file, lang_of, query_gaps, GraphParseError
from aeve_graph.resolve import ImportResolver

# Fallback skip list — used ONLY when the tree is not a git repo. A hardcoded list can never
# anticipate every deps/generated/vendored folder name, which is why the git path below is
# preferred: it defers "what is code" to the developer's own .gitignore.
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist",
             "build", "target", ".tox", ".mypy_cache", "vendor", ".idea", ".next",
             "site-packages"}


def _walk_fs(root):
    """Filesystem walk with the hardcoded skip list — the fallback for non-git trees."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for fn in filenames:
            p = os.path.join(dirpath, fn)
            if lang_of(p):
                yield p


def _git_top(root):
    out = _git(root, "rev-parse", "--show-toplevel")
    return os.path.normpath(out.strip()) if out else None


def _git_listed_files(root):
    """The source files GIT considers part of the repo: tracked + untracked-but-not-ignored.
    This hands the "what is code vs a dependency" decision to .gitignore / .git/info/exclude
    instead of a hardcoded name list — so a differently-named deps / generated / vendored folder
    (third_party/, proto_gen/, a copied SDK) is skipped as long as the developer ignored it, which
    they almost always do. None when `root` is not inside a git repo (caller falls back to walk)."""
    base = _git_top(root)
    if not base:
        return None
    tracked = _git(root, "ls-files", "-z")
    others = _git(root, "ls-files", "-z", "--others", "--exclude-standard")
    if tracked is None and others is None:
        return None
    root_abs = os.path.normpath(os.path.abspath(root)).lower()
    out, seen = [], set()
    for blob in (tracked or "", others or ""):
        for n in blob.split("\0"):
            if not n:
                continue
            p = os.path.normpath(os.path.join(base, n))   # git lists from the repo TOPLEVEL
            if p in seen:
                continue
            seen.add(p)
            under = p.lower() == root_abs or p.lower().startswith(root_abs + os.sep)   # keep only under `root`
            if under and lang_of(p) and os.path.exists(p):
                out.append(p)
    return out


def _load_aeveignore(root):
    """Extra excludes a project can declare in a .aeveignore (gitignore-ish: one glob per line,
    '#' comments) at the repo top or at root — for committed-but-not-source paths (a vendored SDK,
    generated code) a team doesn't want indexed without gitignoring them."""
    pats, seen = [], set()
    for d in (os.path.abspath(root), _git_top(root)):
        if not d or d in seen:
            continue
        seen.add(d)
        fp = os.path.join(d, ".aeveignore")
        if not os.path.isfile(fp):
            continue
        try:
            with open(fp, encoding="utf-8", errors="ignore") as f:
                for line in f:
                    s = line.strip()
                    if s and not s.startswith("#"):
                        pats.append(s.replace("\\", "/").rstrip("/"))
        except Exception:
            pass
    return pats


def _aeveignored(path, root, patterns):
    if not patterns:
        return False
    import fnmatch
    rel = os.path.relpath(path, root).replace("\\", "/")
    segs = rel.split("/")
    for pat in patterns:
        if (pat in segs or fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(rel, pat + "/*")
                or any(fnmatch.fnmatch(s, pat) for s in segs)):
            return True
    return False


def walk(root):
    """Source files to index. Prefer GIT's own view of the repo (respects .gitignore, no
    hardcoded name list); fall back to a filesystem walk with SKIP_DIRS when `root` is not a git
    repo. An optional .aeveignore trims committed-but-not-source paths on top of either source."""
    listed = _git_listed_files(root)
    src = listed if listed is not None else list(_walk_fs(root))
    ig = _load_aeveignore(root)
    for p in src:
        if not _aeveignored(p, root, ig):
            yield p


# --------------------------------------------------------------------------- git

def _git(root, *args):
    try:
        r = subprocess.run(["git", "-C", root] + list(args),
                           capture_output=True, text=True, timeout=30)
        return r.stdout if r.returncode == 0 else None
    except Exception:
        return None


def git_head(root):
    out = _git(root, "rev-parse", "HEAD")
    return out.strip() if out else None


def git_changes(root, old_head):
    """
    -> (changed_paths, deleted_paths) since old_head, including dirty worktree.
    None when git cannot answer (not a repo, unknown commit, git missing) so the
    caller falls back to a full stat walk.
    """
    head = git_head(root)
    if head is None:
        return None
    # git reports paths relative to the repository root, not to -C <dir>. When
    # `root` is a subdirectory of the repo, joining onto `root` doubles the
    # prefix (sub/a.py -> root/sub/a.py) and every change is filtered out, so the
    # index silently goes stale. Resolve the real toplevel and join onto that.
    top = _git(root, "rev-parse", "--show-toplevel")
    base = os.path.normpath(top.strip()) if top else root
    root_abs = os.path.normpath(os.path.abspath(root))
    changed, deleted = set(), set()

    if old_head and old_head != head:
        out = _git(root, "diff", "--name-status", "-M", old_head, head)
        if out is None:
            return None                      # old commit gone (rebase/gc) -> full scan
        for line in out.splitlines():
            parts = line.split("\t")
            if not parts or not parts[0]:
                continue
            status = parts[0][0]
            if status == "D":
                deleted.add(os.path.join(base, parts[1]))
            elif status == "R" and len(parts) >= 3:
                deleted.add(os.path.join(base, parts[1]))
                changed.add(os.path.join(base, parts[2]))
            else:
                changed.add(os.path.join(base, parts[-1]))

    # uncommitted work is always suspect
    out = _git(root, "status", "--porcelain", "--untracked-files=all")
    if out is None:
        return None
    for line in out.splitlines():
        code, name = line[:2], line[3:]
        name = name.split(" -> ")[-1].strip().strip('"')
        p = os.path.join(base, name)
        if "D" in code:
            deleted.add(p)
        else:
            changed.add(p)

    def _in_root(pp):
        try:
            return os.path.commonpath([root_abs, os.path.normpath(os.path.abspath(pp))]) == root_abs
        except ValueError:
            return False
    changed = {p for p in changed if lang_of(p) and _in_root(p) and os.path.exists(p)}
    deleted = {p for p in deleted if lang_of(p) and _in_root(p)}
    return changed, deleted


# ---------------------------------------------------------------------- health

def health(store, live=None):
    """What this graph could NOT do, as a plain dict a caller can render, log or assert on.

    Read from the DATABASE, not from the parse loop, because an incremental build parses
    almost nothing: asking the loop would report a clean bill of health for a repo whose
    every C++ file failed and whose thirty edge-less languages are still edge-less. `live`
    carries the problems that only exist for the span of one build (paths we could not
    open, files we had to repair to decode) and is optional, so a caller holding only a
    store can still ask "is this graph complete?".

    Keys:
      languages_without_symbols    indexed with NO symbols (missing tags query)
      languages_without_relations  symbols but NO edges (missing relations query)
      parse_failures               files the parser rejected — absent or stale in the graph
      parse_failures_new           how many of those THIS build discovered
      parse_failures_skipped       unchanged broken files this build did not re-parse
      io_errors                    paths this build could not stat or open
      encoding_problems            files indexed with U+FFFD substituted for bad bytes
      ok                           True only when every list above is empty
    """
    live = live or {}
    gaps = store.lang_gaps()
    rows = store.failures()
    out = dict(
        languages_without_symbols=sorted(l for l, m in gaps.items() if "symbols" in m),
        languages_without_relations=sorted(l for l, m in gaps.items() if "relations" in m),
        parse_failures=[dict(path=p, lang=lg, detail=d, first_seen=fs)
                        for p, _h, r, d, lg, fs, _ls in rows if r == "parse"],
        parse_failures_new=len(live.get("parse_failures", ())),
        parse_failures_skipped=live.get("skipped_failures", 0),
        io_errors=[dict(path=p, detail=d) for p, d in live.get("io_errors", ())],
        encoding_problems=[dict(path=p, detail=d)
                           for p, d in live.get("encoding_problems", ())])
    out["ok"] = not any(out[k] for k in (
        "languages_without_symbols", "languages_without_relations",
        "parse_failures", "io_errors", "encoding_problems"))
    return out


def format_health(stats, limit=10):
    """Render health() — or a whole build() stats dict — as a short text block.

    Returns "" when the graph is complete, so a caller can write
    `if msg: logger.warning(msg)` without having to know which keys count as a problem.
    That is the missing half of the original diagnostic: it computed a bare list of
    languages and left every caller to invent a presentation, so every caller skipped it.
    """
    h = stats.get("health", stats) if isinstance(stats, dict) else {}
    if not h or h.get("ok", True):
        return ""
    lines = []

    def _paths(label, items):
        if not items:
            return
        lines.append(f"{label} ({len(items)}):")
        for it in items[:limit]:
            lines.append(f"  {it['path']} — {it.get('detail') or ''}".rstrip(" —"))
        if len(items) > limit:
            lines.append(f"  ... and {len(items) - limit} more")

    for key, label in (("languages_without_symbols", "languages indexed with NO symbols"),
                       ("languages_without_relations", "languages indexed with NO edges")):
        if h.get(key):
            lines.append(f"{label} ({len(h[key])}): {', '.join(h[key])}")
    _paths("files that failed to parse", h.get("parse_failures") or [])
    if h.get("parse_failures_skipped"):
        lines.append(f"  ({h['parse_failures_skipped']} unchanged since they failed, "
                     f"not re-parsed)")
    _paths("files skipped on I/O error", h.get("io_errors") or [])
    _paths("files indexed with encoding damage", h.get("encoding_problems") or [])
    return "\n".join(lines)


# ----------------------------------------------------------------------- build

def build(root, db_path, verbose=False, force_full=False):
    root = os.path.abspath(root)
    t0 = time.time()
    store = GraphStore(db_path)
    known = store.known_paths()
    old_head = store.get_meta("git_head")

    stats = dict(method="stat", files_parsed=0, files_cached=0,
                 files_deleted=0, files_hashed=0)

    # ---- 1. what changed? ----
    candidates = None
    if not force_full and known:
        gc = git_changes(root, old_head)
        if gc is not None:
            changed, deleted = gc
            candidates = changed
            stats["method"] = "git"
            for p in deleted:
                if p in known:
                    store.drop_file(p)
                    stats["files_deleted"] += 1
    if candidates is None:
        candidates = set(walk(root))
        for p in known - candidates:            # prune files that vanished
            store.drop_file(p)
            stats["files_deleted"] += 1

    if stats["method"] == "git":
        stats["files_cached"] = len(known) - stats["files_deleted"]

    # Capture who imports the about-to-change files BEFORE the parse loop:
    # drop_file() below deletes their inbound edges, and those edges are owned
    # by unchanged importer files whose raw_rels we would otherwise never
    # re-resolve. Without this the changed file's in-degree decays to 0 on
    # every incremental edit (E3).
    inbound_importers = store.importers_of(candidates)

    # ---- 2. parse only what survives stat + hash ----
    changed_paths = set()
    parsed_langs = set()
    live = dict(io_errors=[], parse_failures=[], encoding_problems=[], skipped_failures=0)
    
    try:
        from server_state import _server_emit
    except ImportError:
        _server_emit = lambda e, p: None

    candidates_list = sorted(candidates)
    total_candidates = len(candidates_list)

    # Cooperative pause: the background prewarm's parse is CPU-bound, so in one
    # process the GIL lets it STARVE the engine thread — a task that starts mid-parse
    # crawls (the 18k-file build otherwise runs straight through a prompt). Yield to an
    # active task exactly as the embed phase does; resume when it ends. Daemon prewarm
    # only — a per-task build_graph must never pause on itself.
    try:
        import threading as _th, time as _tm
        from server_state import current_task as _ct
        _is_prewarm = _th.current_thread().name == "project-prewarm"
    except Exception:
        _is_prewarm, _ct = False, None

    for idx, path in enumerate(candidates_list):
        if _is_prewarm and _ct is not None:
            while getattr(_ct, "running", False):
                _tm.sleep(0.5)
        if idx % max(1, total_candidates // 100) == 0:
            _server_emit("PROJECT_PROGRESS", {
                "status": f"Parsing Code Graph ({idx}/{total_candidates} files)",
                "percent": int(idx / total_candidates * 100)
            })

        try:
            st_ = os.stat(path)
        except OSError as e:
            # Deliberately NOT recorded as a permanent failure: a path we cannot even
            # stat is nearly always a race (git listed it, then it was deleted) or a
            # dangling symlink, and both resolve themselves. It is still a hole in the
            # graph for this build, so it goes in the health report instead of the
            # bare `continue` that used to hide it.
            live["io_errors"].append((path, f"stat: {e.strerror or e}"))
            continue
        prev = store.file_stat(path)
        if prev and prev[1] == st_.st_mtime and prev[2] == st_.st_size:
            if stats["method"] != "git":
                stats["files_cached"] += 1
            continue                                    # untouched: never opened
        try:
            with open(path, "rb") as f:
                raw = f.read()
        except OSError as e:
            # Retried on every build on purpose — a chmod fixes a permissions error
            # without changing mtime or size, so caching this by stat would keep the
            # file out of the graph permanently. One failed open per build is cheap;
            # a file silently missing from the symbol graph is not.
            live["io_errors"].append((path, f"open: {e.strerror or e}"))
            continue
        stats["files_hashed"] += 1
        h = hashlib.sha256(raw).hexdigest()[:16]
        if prev and prev[0] == h:                       # touched but identical
            store.db.execute("UPDATE files SET mtime=?, size=? WHERE path=?",
                             (st_.st_mtime, st_.st_size, path))
            if stats["method"] != "git":
                stats["files_cached"] += 1
            continue
        # Bytes that already failed to parse. Parsing is deterministic, so a retry can
        # only reproduce the same exception at the same cost; the hash is what makes
        # this safe — edit the file and it no longer matches, so a FIXED file is picked
        # up on the very next build without anyone clearing state by hand.
        fail = store.file_failure(path)
        if fail and fail[0] == h:
            live["skipped_failures"] += 1
            continue
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError as e:
            # Indexed anyway — a latin-1 source file still has perfectly good symbols —
            # but every identifier containing a bad byte is silently corrupted to
            # U+FFFD, so find_symbol will never match it. Worth reporting, not worth
            # refusing the file over.
            live["encoding_problems"].append((path, f"not valid UTF-8 at byte {e.start}"))
        try:
            # Raw BYTES, not decoded text. Handing over the decoded str made
            # extract_file hash the U+FFFD-repaired re-encoding while the cache test
            # above hashes the real bytes, so for any non-UTF-8 file the stored hash
            # could never equal the computed one and the file re-parsed on every
            # touch, forever and without a word.
            res = extract_file(path, raw)
        except GraphParseError as e:
            # Recorded against `h` so the next build skips these exact bytes. Existing
            # nodes are left in place on purpose: a half-typed edit should make a
            # file's index stale, not erase the file from the graph.
            store.record_failure(path, h, "parse", str(e), lang_of(path))
            live["parse_failures"].append((path, str(e)))
            continue
        if res is None:
            continue
        lang, _fhash, nlines, nodes, rels = res
        parsed_langs.add(lang)
        store.drop_file(path)
        # Store the hash of the bytes we read — the exact value the cache test at the
        # top of this loop recomputes. extract_file returns the same hash now that it
        # is handed raw bytes; using ours keeps the two ends of the cache tied together
        # even if that ever diverges again.
        store.add_file(path, lang, h, nlines, st_.st_mtime, st_.st_size)
        idmap = {}
        for i, nd in enumerate(nodes):
            idmap[i] = store.add_node(
                path=path, lang=lang, kind=nd["kind"], name=nd["name"], qname=nd["qname"],
                start_line=nd["start_line"], end_line=nd["end_line"],
                batch_start=nd["batch_start"], batch_end=nd["batch_end"],
                signature=nd["sig"], doc=nd.get("doc", ""), parent_id=idmap.get(nd["parent_idx"]))
        for i, nd in enumerate(nodes):
            pid = idmap.get(nd["parent_idx"])
            if pid is not None:
                store.add_edge(pid, idmap[i], "CONTAINS")
        for r in rels:
            store.add_raw(path, lang, r["kind"], r["module"], r["name"], r["child"], r["line"])
        changed_paths.add(path)
        stats["files_parsed"] += 1

    # Persist which query files each language we actually parsed turned out to be
    # missing. The in-memory sets in extract are only filled by a real parse, so an
    # incremental build that parses nothing would otherwise report a clean bill of
    # health for a repo full of edge-less languages. Languages that turn out complete
    # get their row deleted, so shipping the missing .scm heals the report by itself.
    for lang in parsed_langs:
        store.record_lang_gap(lang, query_gaps(lang))
    store.commit()
    stats["parse_s"] = round(time.time() - t0, 2)

    # ---- 3. resolve, incrementally when the file set is stable ----
    t1 = time.time()
    fileset_changed = bool(stats["files_deleted"]) or any(p not in known for p in changed_paths)

    if force_full or not known or fileset_changed:
        targets, stats["resolve_scope"] = None, "full (file set changed)"
    elif not changed_paths:
        targets, stats["resolve_scope"] = [], "skipped (nothing changed)"
    else:
        # Re-resolve the changed files AND every file that imported into them,
        # so inbound edges wiped by drop_file() are rebuilt (E3). Importers are
        # unchanged, so their raw_rels are still present to resolve from.
        scope = set(changed_paths) | {p for p in inbound_importers if p in known}
        targets = sorted(scope)
        stats["resolve_scope"] = (f"partial ({len(changed_paths)} changed "
                                  f"+ {len(targets) - len(changed_paths)} importers)")

    counts = dict(imports=0, imports_resolved=0, imports_exact=0,
                  inherits=0, inherits_resolved=0)
    if targets is None or targets:
        rz = ImportResolver(store, root)
        if targets is None:
            store.db.execute("DELETE FROM edges WHERE kind IN ('IMPORTS','INHERITS')")
        else:
            store.drop_edges_for(targets)
        for rid, path, lang, kind, module, name, child, line in store.raw_rels(paths=targets):
            if kind == "import":
                counts["imports"] += 1
                tgt, conf, why = rz.resolve(module, name, importer=path, lang=lang)
                if tgt:
                    counts["imports_resolved"] += 1
                    counts["imports_exact"] += conf >= 1.0
                    src_nodes = store.nodes_in(path)
                    src_id = src_nodes[0][0] if src_nodes else None
                    dst = None
                    if name:
                        for nid, p2, q2, k2 in store.find_by_name(name):
                            if p2 == tgt:
                                dst = nid; break
                    if dst and src_id:
                        store.add_edge(src_id, dst, "IMPORTS", conf, why)
            elif kind == "inherit":
                counts["inherits"] += 1
                dst, conf, why = rz.resolve_inherit(name, path)
                if dst:
                    counts["inherits_resolved"] += 1
                    src = None
                    if child:
                        for nid, p2, q2, k2 in store.find_by_name(child.split(".")[-1]):
                            if p2 == path:
                                src = nid; break
                    if src:
                        store.add_edge(src, dst, "INHERITS", conf, why)
    else:
        rz = ImportResolver(store, root)

    stats.update(counts)
    h = git_head(root)
    if h:
        store.set_meta("git_head", h)
    store.commit()
    stats.update(store.counts())
    stats["resolve_s"] = round(time.time() - t1, 2)
    # Make the E7 gap visible: any language encountered whose required tags query was
    # missing produced files with zero symbols. Report it rather than letting the empty
    # index look complete. The old version stopped here — it computed the key and no
    # caller ever read it (build()'s own CLI did not print it and repo_map_for threw
    # the whole stats dict away), so "report it" reported it to nobody.
    stats["health"] = health(store, live)
    if stats["health"]["languages_without_symbols"]:      # kept: pre-existing stats key
        stats["languages_without_symbols"] = stats["health"]["languages_without_symbols"]
    return store, rz, stats


if __name__ == "__main__":
    root = sys.argv[1]
    db = sys.argv[2] if len(sys.argv) > 2 else "/tmp/graph/repo.db"
    if os.path.exists(db) and "--fresh" in sys.argv:
        os.remove(db)
    store, rz, st = build(root, db, force_full="--full" in sys.argv)
    for k in ("method", "files_parsed", "files_cached", "files_hashed", "files_deleted",
              "nodes", "raw", "edges", "resolve_scope", "imports", "imports_resolved",
              "imports_exact", "inherits", "inherits_resolved", "parse_s", "resolve_s"):
        print(f"  {k:<18} {st.get(k)}")
    # The whole point of the health surface is that somebody sees it; this list used to
    # omit the one diagnostic build() bothered to compute.
    report = format_health(st)
    print(f"\n{report}" if report else f"  {'health':<18} ok")
    store.close()
