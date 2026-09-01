"""
Edit-applier head-to-head: aider's editblock vs Aeve's batch-scoped replace.

No LLM calls. The model's INTENT is held fixed (same target symbol, same change).
What varies is how imperfectly a model expresses that intent. Both arms receive
the identical perturbed SEARCH/REPLACE pair; we ask where the edit landed.

  aider : replace_most_similar_chunk(whole_file, search, replace)
          aider's real applier, imported from the installed package. Searches
          the WHOLE FILE and has whitespace-flexible fallbacks.
  aeve  : apply_batched_edit(...) with a LineJournal. Searches only the stable
          batch window, and refuses when the anchor is ambiguous in that window.

Outcomes:
  correct - landed inside the intended symbol AND the file still parses
  failed  - applier declined. Cheap: the agent sees the error and retries.
  WRONG   - applier reported success but changed the wrong code, or produced a
            file that no longer parses. Expensive: silent, nothing catches it.
"""
import os, sys, glob, random, tempfile, shutil, ast
from collections import defaultdict
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, r"d:\aider-main\aider-main")
from aider.coders.editblock_coder import replace_most_similar_chunk
from aeve_anchor.symbol_table import SymbolTable
from aeve_anchor.line_journal import LineJournal, apply_batched_edit, BATCH

REPO = "bench_repos/flask/src/flask"
TAG = "# __EDITED__"
PERTURBATIONS = ["exact", "dedent", "overindent", "lead_blank", "dotdotdots", "one_line"]


def parses(t):
    try:
        ast.parse(t); return True
    except SyntaxError:
        return False


def owners(src):
    t = SymbolTable(src, "python")
    units = [(u.unit_start_line, u.unit_end_line, u.qualified_name)
             for u in t.markers.values() if u.node]
    def who(line):
        best, span = None, 10**9
        for a, b, q in units:
            if a <= line <= b and (b - a) < span:
                best, span = q, b - a
        return best
    return who


def collect_cases(path):
    """Two ADJACENT real source lines inside a function = the model's anchor."""
    src = open(path, encoding="utf-8").read()
    t = SymbolTable(src, "python")
    lines = src.split("\n")
    cases = []
    for u in t.markers.values():
        if not u.node or "function" not in u.node.type:
            continue
        lo, hi = u.unit_start_line, min(u.unit_end_line, len(lines) - 1)
        pair = None
        for i in range(lo, hi - 1):
            a, b = lines[i], lines[i + 1]
            if (a.strip() and b.strip()
                    and not a.strip().startswith(("#", '"', "'", "@"))
                    and not b.strip().startswith(("#", '"', "'", "@"))):
                pair = (i, a, b); break
        if not pair:
            continue
        i, a, b = pair
        search = a + "\n" + b
        ind = a[:len(a) - len(a.lstrip())]
        cases.append(dict(sym=u.qualified_name, search=search, ind=ind,
                          replace=search + "\n" + ind + TAG,
                          dupes=src.count(search),
                          b_start=max(1, (u.unit_start_line - 1) // BATCH + 1),
                          b_end=max(1, (u.unit_end_line - 1) // BATCH + 1)))
    return src, cases


def perturb(kind, c):
    s, r, ind = c["search"], c["replace"], c["ind"]
    if kind == "exact":
        return s, r
    if kind == "dedent":                       # model lost the indentation
        d = len(ind)
        return ("\n".join(l[d:] if l.startswith(ind) else l.lstrip() for l in s.split("\n")),
                "\n".join(l[d:] if l.startswith(ind) else l.lstrip() for l in r.split("\n")))
    if kind == "overindent":                   # model added two spaces
        return ("\n".join("  " + l for l in s.split("\n")),
                "\n".join("  " + l for l in r.split("\n")))
    if kind == "lead_blank":                   # model prepended a blank line
        return "\n" + s, r
    if kind == "dotdotdots":                   # model elided the middle with ...
        a, b = s.split("\n")
        return a + "\n...\n" + b, a + "\n...\n" + b + "\n" + ind + TAG
    if kind == "one_line":                     # model quoted only the first line
        a = s.split("\n")[0]
        return a, a + "\n" + ind + TAG
    return s, r


files = [f for f in sorted(glob.glob(os.path.join(REPO, "**", "*.py"), recursive=True))
         if os.path.getsize(f) > 4000]
random.seed(3)
work = tempfile.mkdtemp()
res = defaultdict(lambda: defaultdict(int))
res_dup = defaultdict(lambda: defaultdict(int))
n_cases = 0

for path in files:
    src, cases = collect_cases(path)
    random.shuffle(cases)
    for c in cases[:25]:
        n_cases += 1
        for kind in PERTURBATIONS:
            s, r = perturb(kind, c)

            out = None
            try:
                out = replace_most_similar_chunk(src, s, r)
            except Exception:
                out = None
            if not out or TAG not in out:
                o = "failed"
            elif not parses(out):
                o = "WRONG"
            else:
                who = owners(out)
                ln = next(i for i, l in enumerate(out.split("\n"), 1) if TAG in l)
                o = "correct" if who(ln) == c["sym"] else "WRONG"
            res[("aider", kind)][o] += 1
            if c["dupes"] > 1: res_dup[("aider", kind)][o] += 1

            wf = os.path.join(work, "w.py")
            open(wf, "w", newline="").write(src)
            st, _ = apply_batched_edit(wf, list(range(c["b_start"], c["b_end"] + 1)),
                                       s, r, LineJournal(), wf)
            new = open(wf, encoding="utf-8").read()
            if st != "applied" or TAG not in new:
                o = "failed"
            elif not parses(new):
                o = "WRONG"
            else:
                who = owners(new)
                ln = next(i for i, l in enumerate(new.split("\n"), 1) if TAG in l)
                o = "correct" if who(ln) == c["sym"] else "WRONG"
            res[("aeve", kind)][o] += 1
            if c["dupes"] > 1: res_dup[("aeve", kind)][o] += 1

shutil.rmtree(work, ignore_errors=True)


def table(d, title):
    print(f"\n{title}")
    print(f"{'perturbation':<13}{'aider ok':>10}{'fail':>7}{'WRONG':>7}   |"
          f"{'aeve ok':>10}{'fail':>7}{'WRONG':>7}")
    tot = {"aider": defaultdict(int), "aeve": defaultdict(int)}
    for k in PERTURBATIONS:
        row = ""
        for arm in ("aider", "aeve"):
            c = d[(arm, k)]; t = sum(c.values()) or 1
            for x in ("correct", "failed", "WRONG"): tot[arm][x] += c[x]
            row += f"{c['correct']/t:>9.0%}{c['failed']/t:>7.0%}{c['WRONG']/t:>7.0%}"
            row += "   |" if arm == "aider" else ""
        print(f"{k:<13}{row}")
    print("-" * 62)
    row = ""
    for arm in ("aider", "aeve"):
        t = sum(tot[arm].values()) or 1
        row += f"{tot[arm]['correct']/t:>9.0%}{tot[arm]['failed']/t:>7.0%}{tot[arm]['WRONG']/t:>7.0%}"
        row += "   |" if arm == "aider" else ""
    print(f"{'OVERALL':<13}{row}")


print(f"repo: {REPO}   cases: {n_cases}   trials: {n_cases*len(PERTURBATIONS)*2}")
table(res, "ALL CASES")
dn = sum(res_dup[("aider", k)][o] for k in PERTURBATIONS for o in ("correct", "failed", "WRONG"))
if dn:
    table(res_dup, f"SUBSET: anchor not unique in file ({dn//len(PERTURBATIONS)} cases)")
