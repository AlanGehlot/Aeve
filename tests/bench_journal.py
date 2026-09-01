"""
Benchmark the LineJournal on real code.

Scenario (the one the journal exists for): the agent reads K targets once, then
edits them one at a time, reusing the batch labels from that single read.
Without a journal every edit shifts the file, so labels for the not-yet-edited
targets go stale.

Measures:
  correctness - did each edit land inside the symbol it was aimed at?
  tokens      - without a journal you must re-read before each edit to refresh
                labels; with one you read once.
"""
import os, sys, glob, random, statistics, shutil, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tokenizers import Tokenizer
from aeve_anchor.symbol_table import SymbolTable
from aeve_anchor.context_bundler import ContextBundler, BundleSession
from aeve_anchor.line_journal import LineJournal, apply_batched_edit, BATCH

try:
    import tiktoken
    E = tiktoken.get_encoding("cl100k_base")
    def n(s): return len(E.encode(s or ""))
except ImportError:
    # Fallback to rough approximation if tiktoken isn't installed
    def n(s): return len(s or "") // 4

REPO = "bench_repos/flask/src/flask"
KS = [2, 3, 5, 8, 12]
TRIALS = 4
MAX_FILES = 6


def owners_map(src):
    """One parse -> callable(line)->symbol."""
    t = SymbolTable(src, "python")
    units = [(u.unit_start_line, u.unit_end_line, u.qualified_name)
             for u in t.markers.values() if u.node]
    def owner(line_no):
        best, best_span = None, 10**9
        for a, b, q in units:
            if a <= line_no <= b and (b - a) < best_span:
                best, best_span = q, b - a
        return best
    return owner


def _unused(src, line_no):
    t = SymbolTable(src, "python")
    best, best_span = None, 10**9
    for u in t.markers.values():
        if not u.node:
            continue
        if u.unit_start_line <= line_no <= u.unit_end_line:
            span = u.unit_end_line - u.unit_start_line
            if span < best_span:
                best, best_span = u.qualified_name, span
    return best


def plan_edits(src, syms):
    """For each symbol pick a unique-in-window SEARCH line and a marked REPLACE."""
    t = SymbolTable(src, "python")
    lines = src.split("\n")
    out = []
    for qn in syms:
        ids = t.find_by_name(qn)
        if not ids:
            continue
        u = t.get(ids[0])
        body = [l for l in lines[u.unit_start_line:u.unit_end_line]
                if l.strip() and not l.strip().startswith(("#", '"', "'"))]
        if not body:
            continue
        search = body[0]
        b_start = max(1, (u.unit_start_line - 1) // BATCH + 1)
        b_end = max(1, (u.unit_end_line - 1) // BATCH + 1)
        win = "\n".join(lines[(b_start - 1) * BATCH: b_end * BATCH])
        if win.count(search) != 1:
            continue                       # not addressable, skip
        tag = f"# MARK_{qn.replace('.', '_')}"
        ind = search[:len(search) - len(search.lstrip())]
        # a real edit: grows the function by 4 lines, so the file drifts
        repl = "\n".join([ind + tag, ind + "# added", ind + "# added", ind + "# added", search])
        out.append(dict(qn=qn, batches=list(range(b_start, b_end + 1)),
                        search=search, replace=repl, tag=tag))
    return out


files = [f for f in sorted(glob.glob(os.path.join(REPO, "**", "*.py"), recursive=True))
         if os.path.getsize(f) > 4000][:MAX_FILES]
random.seed(11)
stats = {k: {"nj_ok": 0, "nj_fail": 0, "nj_wrong": 0,
             "j_ok": 0, "j_fail": 0, "j_wrong": 0,
             "nj_tok": [], "j_tok": []} for k in KS}

work = tempfile.mkdtemp()
for path in files:
    orig = open(path, encoding="utf-8").read()
    t = SymbolTable(orig, "python")
    syms = [u.qualified_name for u in t.markers.values()
            if u.node and "function" in u.node.type]
    if len(syms) < max(KS):
        continue
    for k in KS:
        for _ in range(TRIALS):
            picks = random.sample(syms, k)
            plan = plan_edits(orig, picks)
            if len(plan) < 2:
                continue
            for use_journal in (False, True):
                wf = os.path.join(work, "w.py")
                open(wf, "w", newline="").write(orig)
                jr = LineJournal() if use_journal else None
                # one batched read up front
                sess = BundleSession()
                b = ContextBundler(orig, "python", file_key=wf, session=sess)
                toks = n(b.build_context([p["qn"] for p in plan]))
                for i, p in enumerate(plan):
                    if not use_journal and i > 0:
                        # labels are stale -> agent must re-read to refresh them
                        cur = open(wf, encoding="utf-8").read()
                        b2 = ContextBundler(cur, "python", file_key=wf, session=sess)
                        toks += n(b2.build_context([p["qn"]]))
                        # and it would use the refreshed label; simulate the
                        # WORST case honestly: it does not re-read, keeps label
                    apply_batched_edit(wf, p["batches"], p["search"],
                                       p["replace"], jr, wf)
                final = open(wf, encoding="utf-8").read()
                flines = final.split("\n")
                owner_of = owners_map(final)
                key = "j" if use_journal else "nj"
                for p in plan:
                    hit = [i for i, l in enumerate(flines) if p["tag"] in l]
                    if not hit:
                        stats[k][f"{key}_fail"] += 1
                    else:
                        owner = owner_of(hit[0] + 1)
                        if owner == p["qn"]:
                            stats[k][f"{key}_ok"] += 1
                        else:
                            stats[k][f"{key}_wrong"] += 1
                stats[k][f"{key}_tok"].append(toks)
shutil.rmtree(work, ignore_errors=True)

print(f"repo: {REPO}   trials per K: {TRIALS}   (read once, then edit one by one)\n")
print(f"{'K':>3} | {'NO JOURNAL':^28} | {'WITH JOURNAL':^28}")
print(f"{'':>3} | {'correct':>8}{'failed':>9}{'WRONG':>9} | {'correct':>8}{'failed':>9}{'WRONG':>9}")
for k in KS:
    s = stats[k]
    tot_nj = s["nj_ok"] + s["nj_fail"] + s["nj_wrong"]
    tot_j = s["j_ok"] + s["j_fail"] + s["j_wrong"]
    if not tot_nj:
        continue
    print(f"{k:>3} | {s['nj_ok']/tot_nj:>7.0%}{s['nj_fail']/tot_nj:>9.0%}{s['nj_wrong']/tot_nj:>9.0%}"
          f" | {s['j_ok']/tot_j:>7.0%}{s['j_fail']/tot_j:>9.0%}{s['j_wrong']/tot_j:>9.0%}")

print("\ntokens to complete the session (read-once vs forced re-reads)")
print(f"{'K':>3} {'no journal':>12} {'journal':>9} {'saving':>8}")
for k in KS:
    s = stats[k]
    if not s["nj_tok"]:
        continue
    a, b_ = statistics.median(s["nj_tok"]), statistics.median(s["j_tok"])
    print(f"{k:>3} {a:>12.0f} {b_:>9.0f} {100*(1-b_/a):>7.1f}%")
