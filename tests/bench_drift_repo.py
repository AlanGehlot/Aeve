"""
Real-repo stress test for drift_guard, per the "clone a repo and make random
overlapping / non-overlapping edits" idea.

For each function in real third-party code (requests / click / flask), we build:

  BASE    the file as-is
  OURS    BASE with function F's body mutated (our pending edit)
  THEIRS  BASE with SEVERAL other functions mutated (the drift that landed):
            - INTERFERE trials mutate a DIRECT CALLEE of F (F literally calls G),
              plus a couple of unrelated functions  -> ground truth: interferes
            - SAFE trials mutate only functions with NO link to F at all
              (no call either way, no shared module global) -> ground truth: safe

Ground truth comes from an INDEPENDENT oracle — textual `G(` call detection and
an AST global-touch check — NOT from drift_guard, so this is not circular. To
keep INTERFERE labels rock-solid, the callee G must be a top-level function
defined in the file whose name is neither imported nor a builtin, so "F calls G"
is unambiguous.

What matters: FALSE NEGATIVES (a real direct-callee conflict called safe) are
drift_guard bugs. False positives are just needless escalations.
"""
import ast
import builtins as _builtins
import copy
import os
import random
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from drift_guard import assess, module_symbols, changed_symbols   # noqa: E402


def _registers(base_src, edited_src, must_include):
    """True iff the edit actually shows up as a changed symbol drift_guard can
    see (guards against duplicate-name / overload artifacts making a bogus
    trial). `must_include` is a set of keys at least one of which must change."""
    b, o = module_symbols(base_src), module_symbols(edited_src)
    if b is None or o is None:
        return False
    ch = changed_symbols(b, o)
    return bool(ch & set(must_include))

_BUILTINS = set(dir(_builtins))
# Point at any Python source dirs on the command line, e.g.
#   git clone --depth 1 https://github.com/psf/requests
#   python bench_drift_repo.py requests/src/requests
# Falls back to the three repos this prototype was measured on.
REPOS = sys.argv[1:] or ["/root/requests/src/requests",
                         "/root/click/src/click", "/root/flask/src/flask"]
_DEF_RE = re.compile(r'^\s*(async\s+)?def\b')


def _body_text(seg):
    """Function source with the decorator+def header removed, so a function's
    OWN name in its signature (e.g. `def __getattr__(...)`) isn't mistaken for a
    call to a same-named function elsewhere."""
    lines = seg.split("\n")
    for i, l in enumerate(lines):
        if _DEF_RE.match(l):
            return "\n".join(lines[i + 1:])
    return seg


def py_files(dirs):
    out = []
    for d in dirs:
        for root, _, files in os.walk(d):
            out += [os.path.join(root, f) for f in files if f.endswith(".py")]
    return sorted(out)


def qual_functions(tree):
    out = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append((node.name, node, False))
        elif isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out.append((f"{node.name}.{sub.name}", sub, True))
    return out


def module_globals(tree):
    g = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            g.add(node.name)
        elif isinstance(node, ast.Assign):
            g |= {t.id for t in node.targets if isinstance(t, ast.Name)}
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            g.add(node.target.id)
    return g


def imported_names(tree):
    names = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            names |= {(a.asname or a.name.split(".")[0]) for a in n.names}
        elif isinstance(n, ast.ImportFrom):
            names |= {(a.asname or a.name) for a in n.names}
    return names


def func_globals(node, mglobals):
    touched, declared = set(), set()
    for n in ast.walk(node):
        if isinstance(n, ast.Global):
            declared |= set(n.names)
        elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id in mglobals:
            touched.add(n.id)
    return touched | declared


def find_node(tree, qual):
    if "." in qual:
        cls, meth = qual.split(".", 1)
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name == cls:
                for sub in node.body:
                    if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                            and sub.name == meth:
                        return sub
        return None
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == qual:
            return node
    return None


def mutate_body(tree, qual):
    node = find_node(tree, qual)
    if node is None:
        return False
    node.body.insert(0, ast.parse("__drift_marker = 4242").body[0])
    return True


def mutate_sig(tree, qual):
    node = find_node(tree, qual)
    if node is None:
        return False
    node.args.kwonlyargs.append(ast.arg(arg="__drift_extra"))
    node.args.kw_defaults.append(ast.parse("None").body[0].value)
    return True


def build_trials(files, rng, per_file=8):
    from collections import Counter
    trials = []
    skipped = [0]
    for path in files:
        try:
            src = open(path, encoding="utf-8").read()
            tree = ast.parse(src)
        except Exception:
            continue
        funcs = qual_functions(tree)
        if len(funcs) < 4:
            continue
        mg = module_globals(tree)
        imported = imported_names(tree)
        names = {q: q.split(".")[-1] for q, _, _ in funcs}
        seg = {q: (ast.get_source_segment(src, n) or "") for q, n, _ in funcs}
        bodyseg = {q: _body_text(seg[q]) for q in seg}
        gt = {q: func_globals(n, mg) for q, n, _ in funcs}
        # drop duplicate-named defs (e.g. @overload stubs): drift_guard keys by
        # name, so a duplicate can't be told apart and makes an ambiguous trial
        cnt = Counter(q for q, _, _ in funcs)
        uniq = {q for q, c in cnt.items() if c == 1}
        quals = [q for q, _, _ in funcs if q in uniq]
        toplevel = {q for q, _, ism in funcs if not ism and q in uniq}

        def calls(a, b):
            # look in the BODY only, and never treat a same simple-name as a call
            if names[a] == names[b]:
                return False
            return re.search(r'\b' + re.escape(names[b]) + r'\s*\(',
                             bodyseg[a]) is not None

        def linked(a, b):
            if a == b:
                return True
            if calls(a, b) or calls(b, a):
                return True
            return bool(gt[a] & gt[b])

        base = ast.unparse(tree)

        # ---- INTERFERE: F directly calls a top-level, in-file, non-imported G
        inter = []
        for F in quals:
            for G in quals:
                if (G in toplevel and F != G and names[G] not in imported
                        and names[G] not in _BUILTINS and calls(F, G)):
                    inter.append((F, G))
                    break
        rng.shuffle(inter)
        for F, G in inter[:per_file // 2]:
            extra = [h for h in quals if not linked(F, h) and h not in (F, G)]
            rng.shuffle(extra)
            t = copy.deepcopy(tree); mutate_body(t, F); ours = ast.unparse(t)
            t = copy.deepcopy(tree)
            (mutate_sig if rng.random() < 0.4 else mutate_body)(t, G)
            for e in extra[:2]:
                mutate_body(t, e)
            theirs = ast.unparse(t)
            if not (_registers(base, ours, {F}) and _registers(base, theirs, {G})):
                skipped[0] += 1
                continue
            trials.append((path, F, [G] + extra[:2], "INTERFERE", base, ours, theirs))

        # ---- SAFE: F plus only fully-unlinked functions
        safe = [(F, [h for h in quals if not linked(F, h)]) for F in quals]
        safe = [(F, u) for F, u in safe if len(u) >= 1]
        rng.shuffle(safe)
        for F, unrelated in safe[:per_file // 2]:
            rng.shuffle(unrelated)
            targets = unrelated[:rng.randint(1, 3)]
            t = copy.deepcopy(tree); mutate_body(t, F); ours = ast.unparse(t)
            t = copy.deepcopy(tree)
            for e in targets:
                mutate_body(t, e)
            theirs = ast.unparse(t)
            if not (_registers(base, ours, {F})
                    and _registers(base, theirs, set(targets))):
                skipped[0] += 1
                continue
            trials.append((path, F, targets, "SAFE", base, ours, theirs))
    return trials, skipped[0]


def main():
    rng = random.Random(0)
    files = py_files(REPOS)
    trials, skipped = build_trials(files, rng)
    tp = tn = fp = fn = 0
    fns, fps, samples = [], [], []
    for path, F, targets, label, base, ours, theirs in trials:
        v = assess(base, ours, theirs)
        pred = v.interferes
        actual = (label == "INTERFERE")
        if pred and actual:
            tp += 1
        elif not pred and not actual:
            tn += 1
        elif pred and not actual:
            fp += 1
            fps.append((path, F, targets, v.reasons[:1]))
        else:
            fn += 1
            fns.append((path, F, targets, v.reasons[:1]))
        if len(samples) < 6:
            samples.append((os.path.basename(path), F, targets, label,
                            "INTERFERE" if pred else "SAFE"))

    total = len(trials)
    acc = (tp + tn) / total if total else 0
    prec = tp / (tp + fp) if (tp + fp) else 1.0
    rec = tp / (tp + fn) if (tp + fn) else 1.0
    print(f"repos: requests, click, flask   files scanned: {len(files)}")
    print(f"trials: {total}   (INTERFERE={tp+fn}  SAFE={tn+fp})   "
          f"skipped degenerate: {skipped}")
    print(f"confusion:  TP={tp}  TN={tn}  FP={fp}  FN={fn}")
    print(f"accuracy={acc:.1%}  precision={prec:.1%}  recall={rec:.1%}")
    print()
    print("sample trials (file :: our-edit -> their-edits => verdict):")
    for f, F, tg, lab, pred in samples:
        print(f"  {f} :: {F} -> {tg}  truth={lab} pred={pred}")
    print()
    print(f"FALSE NEGATIVES (missed real conflicts — must be 0): {fn}")
    for path, F, tg, why in fns[:12]:
        print(f"  {os.path.basename(path)} :: {F} calls {tg} -> {why}")
    print(f"\nfalse positives (needless escalations): {fp}")
    for path, F, tg, why in fps[:6]:
        print(f"  {os.path.basename(path)} :: {F} -> {why}")
    print("\nRESULT:", "PASS — no missed conflicts on real code" if fn == 0
          else f"FAIL — {fn} missed conflicts")
    return fn == 0


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
