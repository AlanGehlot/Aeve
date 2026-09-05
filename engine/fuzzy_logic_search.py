"""
fuzzy_logic_search v2 — locate LOGIC/MATH/MUTATION/DATA bugs by STRUCTURAL match.

The LLM turns a complaint into a constrained signature:
    {domain_keywords, target_variables, target_operators}
and this tool ranks the code whose structure matches. v2 fixes the misses found on
real repos:

  * DATA BLOCKS   module-level / class-body assignments (SENSOR_TYPES = (...)) are now
                  chunked and scored — bugs don't only live in `def`s.
  * STRING KEYS   string literals are atomized (camelCase split) and matched, so a
                  dict-key swap ("temperatureMax" vs "temperatureMin") is visible.
  * IDF RANKING   BM25 (rank_bm25) + IDF-weighted structural scoring, so terms that
                  appear everywhere (`temperature`, `time`) stop drowning the rare,
                  discriminating ones (`native_templow`, `temperatureMax`).
  * FAST FUZZY    rapidfuzz for identifier matching (disc_rate ~ discount_rate).
  * RG GATE       Stage 1 can ripgrep-gate on operators∪variables (see prefilter_*).

Operator signatures are normalized so inverted forms are nameable:
  `x is None`->"is None"  `x is not None`->"is not None"  `a - b`->"-"  return True/False.
"""
from __future__ import annotations
import os, re, math, shutil, subprocess
from typing import Dict, List, Optional
from tree_sitter_language_pack import get_parser

try:
    from rapidfuzz import fuzz, process as _rf_process
    def _ratio(a, b): return fuzz.ratio(a, b) / 100.0
    def _best_ratio(q, choices, cutoff):
        """Best fuzzy score of `q` against `choices`, C-level with an early cutoff.
        extractOne short-circuits under the hood, so this is far cheaper than a
        Python max() over every atom — and returns 0 when nothing clears cutoff."""
        m = _rf_process.extractOne(q, choices, scorer=fuzz.ratio,
                                   score_cutoff=cutoff * 100.0)
        return (m[1] / 100.0) if m else 0.0
except Exception:
    import difflib
    def _ratio(a, b): return difflib.SequenceMatcher(None, a, b).ratio()
    def _best_ratio(q, choices, cutoff):
        best = 0.0
        for a in choices:
            r = difflib.SequenceMatcher(None, q, a).ratio()
            if r > best: best = r
        return best if best >= cutoff else 0.0
try:
    from rank_bm25 import BM25Okapi
except Exception:
    BM25Okapi = None

_CAMEL = re.compile(r"[a-z]+|[A-Z][a-z]*|[0-9]+")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

def _atoms(word: str) -> set:
    """lowercase whole + snake pieces + camelCase pieces (len>=2)."""
    out = set(); wl = word.lower()
    if len(wl) >= 2: out.add(wl)
    for p in wl.split("_"):
        if len(p) >= 2: out.add(p)
    for p in _CAMEL.findall(word):
        pl = p.lower()
        if len(pl) >= 2: out.add(pl)
    return out

# ---- AST operator extraction ---------------------------------------------------
_CMP, _BIN, _BOOL = "comparison_operator", "binary_operator", "boolean_operator"
def _op_sigs(node, src: bytes) -> List[str]:
    t = node.type
    if t == _CMP:
        ops = [c for c in node.children if not c.is_named]
        optxt = " ".join(src[c.start_byte:c.end_byte].decode("utf8", "replace") for c in ops).strip()
        has_none = any(c.is_named and c.type == "none" for c in node.children)
        if optxt in ("is", "is not") and has_none:
            return [f"{optxt} None"]
        return [optxt] if optxt else []
    if t in (_BIN, _BOOL):
        return [src[c.start_byte:c.end_byte].decode("utf8", "replace").strip()
                for c in node.children if not c.is_named]
    if t == "not_operator":
        return ["not"]
    return []

def _emit(byline, ln, key, val):
    d = byline.setdefault(ln, {"atoms": set(), "ops": []})
    if key == "ops": d["ops"].append(val)
    else: d["atoms"].add(val)

def _signature(node, src: bytes):
    """per-line {atoms, ops} + flat token bag (atoms + operator sigs) for a block."""
    byline: Dict[int, Dict] = {}
    tokens: List[str] = []
    stack = [node]
    while stack:
        n = stack.pop(); ln = n.start_point[0]
        if n.type == "identifier":
            for a in _atoms(src[n.start_byte:n.end_byte].decode("utf8", "replace")):
                tokens.append(a); _emit(byline, ln, "atom", a)
        elif n.type == "string":
            txt = src[n.start_byte:n.end_byte].decode("utf8", "replace")
            for w in _IDENT.findall(txt):
                for a in _atoms(w):
                    tokens.append(a); _emit(byline, ln, "atom", a)
        elif n.type in (_CMP, _BIN, _BOOL, "not_operator"):
            for s in _op_sigs(n, src):
                tokens.append(s); _emit(byline, ln, "ops", s)
        elif n.type == "return_statement":
            tokens.append("ReturnStatement"); _emit(byline, ln, "ops", "ReturnStatement")
            for c in n.children:
                if c.type in ("true", "false"):
                    s = "return True" if c.type == "true" else "return False"
                    tokens.append(s); _emit(byline, ln, "ops", s)
        elif n.type == "except_clause":
            for c in n.children:
                if c.is_named and c.type in ("identifier", "attribute", "dotted_name"):
                    s = "except " + src[c.start_byte:c.end_byte].decode("utf8", "replace")
                    tokens.append(s); _emit(byline, ln, "ops", s); break
        stack.extend(n.children)
    return byline, tokens

# ---- Stage 2: blocks = functions + module/class-level DATA ----------------------
def _iter_blocks(root, src: bytes):
    stack = [root]
    while stack:
        n = stack.pop()
        if n.type in ("function_definition", "method_definition", "function_declaration"):
            nm = n.child_by_field_name("name")
            name = src[nm.start_byte:nm.end_byte].decode("utf8", "replace") if nm else "<anon>"
            yield name, n, "fn"
        stack.extend(n.children)
    def _try(a):
        if a.type != "assignment": return None
        left = a.child_by_field_name("left"); right = a.child_by_field_name("right")
        if left is None or right is None: return None
        multiline = (right.end_point[0] - right.start_point[0]) >= 1
        if right.type in ("tuple", "list", "dictionary", "set", "call") or multiline:
            return src[left.start_byte:left.end_byte].decode("utf8", "replace").strip()
        return None
    def scan(scope):
        for c in scope.children:
            if c.type == "assignment":                     # top-level: direct assignment
                nm = _try(c)
                if nm: yield nm, c, "data"
            elif c.type == "expression_statement":         # class body / other grammars
                for a in c.children:
                    nm = _try(a)
                    if nm: yield nm, a, "data"
            elif c.type == "class_definition":
                body = c.child_by_field_name("body")
                if body: yield from scan(body)
    yield from scan(root)

# ---- Stage 1 sieves ------------------------------------------------------------
_SKIP = {".git", "__pycache__", "node_modules", ".venv", "venv", "dist", "build"}
_EXTS = (".py", ".js", ".ts", ".rs", ".go", ".java")

# Home-Assistant entity-PLATFORM domains: `components/<platform>/` holds the shared
# base entity class, almost never the bug when a *specific integration* misbehaves.
_PLATFORM_DOMAINS = {
    "light", "sensor", "binary_sensor", "switch", "climate", "cover", "fan",
    "media_player", "lock", "vacuum", "camera", "number", "select", "button",
    "water_heater", "humidifier", "alarm_control_panel", "device_tracker", "weather",
    "update", "event", "siren", "valve", "text", "time", "date", "datetime", "image",
    "calendar", "remote", "scene", "notify", "todo", "lawn_mower", "wake_word"}

def _integration_of(rel):
    """The integration folder a file belongs to (…/components/<integration>/…)."""
    p = rel.replace("\\", "/").split("/")
    if "components" in p:
        i = p.index("components")
        if i + 1 < len(p):
            return p[i + 1].lower()
    return (p[0].lower() if p else "")

_FILE_TEXT = {}                      # (abspath, mtime) -> lowercased content (batch reuse)
_FILE_BLOCKS = {}                    # (abspath, mtime) -> parsed+chunked blocks (batch reuse)
def prefilter(root, keywords, variables, cap=20, max_bytes=400_000):
    terms = [t.lower() for t in (list(keywords) + list(variables)) if t]
    if not terms: return []
    scored = []
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in _SKIP]
        for fn in fns:
            if not fn.endswith(_EXTS): continue
            p = os.path.join(dp, fn)
            try:
                mt = os.path.getmtime(p)
                if os.path.getsize(p) > max_bytes: continue
            except OSError: continue
            low = _FILE_TEXT.get((p, mt))
            if low is None:
                try: low = open(p, "r", encoding="utf-8", errors="replace").read().lower()
                except Exception: continue
                _FILE_TEXT[(p, mt)] = low          # read each file once across all prompts
            hits = sum(low.count(t) for t in terms)
            if hits: scored.append((hits, os.path.relpath(p, root).replace("\\", "/")))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [rel for _, rel in scored[:cap]]

def prefilter_ripgrep(root, keywords, variables, operators, cap=20, gate=True):
    """rg sieve. gate=True: keep only files containing an operator OR variable (the
    bug-shape) — a file without them can't score. Rank survivors by keyword density."""
    if not shutil.which("rg"): return None
    gate_terms = [t for t in (list(operators) + list(variables)) if t]
    def rg_files(terms, mode):
        if not terms: return {}
        args = ["rg", mode, "--no-messages", "-F", "-i"]
        for t in terms: args += ["-e", t]
        for e in _EXTS: args += ["-g", f"*{e}"]
        args.append(root)
        try: out = subprocess.run(args, capture_output=True, text=True, timeout=30).stdout
        except Exception: return {}
        d = {}
        for line in out.splitlines():
            path, _, c = line.rpartition(":")
            try: n = int(c)
            except ValueError: continue
            d[os.path.relpath(path, root).replace("\\", "/")] = d.get(path, 0) + n
        return d
    allowed = None
    if gate and gate_terms:
        args = ["rg", "-l", "--no-messages", "-F", "-i"]
        for t in gate_terms: args += ["-e", t]
        for e in _EXTS: args += ["-g", f"*{e}"]
        args.append(root)
        try:
            out = subprocess.run(args, capture_output=True, text=True, timeout=30).stdout
            allowed = {os.path.relpath(x, root).replace("\\", "/") for x in out.splitlines()}
        except Exception: allowed = None
    dens = rg_files([t for t in keywords if t], "--count-matches")
    if allowed is not None:
        dens = {f: dens.get(f, 0) for f in allowed} or {f: 1 for f in allowed}
    ranked = sorted(dens.items(), key=lambda x: (-x[1], x[0]))
    return [rel for rel, _ in ranked[:cap]]

# ---- re-ranking (v3) -----------------------------------------------------------
def _passage(b):
    """Sentence-ize a code block for an ms-marco cross-encoder — raw code is OOD for
    it (scores ~0), but a prose framing (name + file + the identifiers/keys it uses +
    a few lines) is in-distribution and surfaces buried tokens like `V_RGBW`."""
    uses = " ".join(sorted(set(b.get("_tokens", [])))[:40])
    head = "\n".join(b["raw"].splitlines()[:6])
    kind = "data table" if b.get("kind") == "data" else "function"
    return f"{kind} {b['name']} in {b['file']}. Identifiers and keys used: {uses}. Code:\n{head}"[:1400]


_RANKER_CACHE = {}
def _get_ranker(model, cache_dir):
    """Load the FlashRank model ONCE and reuse it — re-instantiating per call reloads
    ~34 MB from disk every time (dominates a multi-query batch)."""
    key = (model, cache_dir)
    if key not in _RANKER_CACHE:
        from flashrank import Ranker
        _RANKER_CACHE[key] = (Ranker(model_name=model, cache_dir=cache_dir) if cache_dir
                              else Ranker(model_name=model))
    return _RANKER_CACHE[key]


def _ce_rerank(query_text, ranked, top, model="ms-marco-MiniLM-L-12-v2", cache_dir=None):
    """Cross-encoder rerank of the structural top-N: reads (symptom, framed-block)
    JOINTLY, so it can lift a block whose discriminating token was never in the query.
    Guarded: if flashrank / its model isn't available (offline), returns `ranked`
    unchanged. Fuses the structural order and the CE order with Reciprocal Rank Fusion."""
    if not query_text or len(ranked) < 2:
        return ranked
    try:
        from flashrank import RerankRequest
        rk = _get_ranker(model, cache_dir)
        cand = ranked[:top]
        passages = [{"id": i, "text": _passage(b)} for i, b in enumerate(cand)]
        res = rk.rerank(RerankRequest(query=query_text, passages=passages))
        ce_pos = {o["id"]: p for p, o in enumerate(res)}          # 0 = best per CE
        k = 60
        for i, b in enumerate(cand):
            b["score"] = round(1000.0 * (1.0 / (k + i) + 1.0 / (k + ce_pos.get(i, i))), 4)
        cand.sort(key=lambda b: -b["score"])
        return cand + ranked[top:]
    except Exception:
        return ranked


def _mmr_by_rank(items, lam=0.6, cap=300):
    """Diversity re-rank (MMR-style): a file already near the top is down-weighted so
    one term-rich file (e.g. the base platform) can't monopolise the head — the next
    file's best block surfaces. Relevance = position rank; penalty = lam^(#same-file)."""
    head, tail = items[:cap], items[cap:]
    remaining = list(enumerate(head)); out = []; cnt = {}
    while remaining:
        bi, best, ba = None, None, -1.0
        for idx, (pos, b) in enumerate(remaining):
            adj = (1.0 / (1.0 + pos)) * (lam ** cnt.get(b["file"], 0))
            if adj > ba:
                ba, best, bi = adj, b, idx
        remaining.pop(bi); out.append(best)
        cnt[best["file"]] = cnt.get(best["file"], 0) + 1
    return out + tail


# ---- top-level -----------------------------------------------------------------
def fuzzy_logic_search(root, domain_keywords, target_variables, target_operators,
                       top_k=3, file_cap=20, only_files=None, only_integrations=None,
                       use_rg=True, w_bm25=1.0,
                       w_op=2.0, w_var=3.0, w_prox=5.0, var_thresh=0.86,
                       query_text=None, rerank=True, rerank_top=40, mmr=True,
                       mmr_lambda=0.6, base_penalty=0.45,
                       rerank_model="ms-marco-MiniLM-L-12-v2", rerank_cache_dir=None):
    if only_files is not None:
        files = only_files
    else:
        files = (prefilter_ripgrep(root, domain_keywords, target_variables, target_operators, cap=file_cap)
                 if use_rg else None)
        if not files:
            files = prefilter(root, domain_keywords, target_variables, cap=file_cap)
    # PRODUCTION SCOPE HOOK: when the caller knows which integrations are actually
    # installed/configured (from the user's config entries or an error-log traceback),
    # restrict to them — this is what collapses "cross-integration drowning" at real
    # repo scale, since the symptom text alone rarely names the integration.
    if only_integrations:
        want = {s.lower() for s in only_integrations}
        files = [f for f in files if _integration_of(f) in want]
    parser = get_parser("python")
    blocks = []
    for rel in files:
        p = os.path.join(root, rel)
        try:
            mt = os.path.getmtime(p)
        except OSError: continue
        fb = _FILE_BLOCKS.get((p, mt))
        if fb is None:                             # parse + chunk each file ONCE, reuse across prompts
            try:
                src = open(p, "rb").read(); tree = parser.parse(src)
            except Exception:
                _FILE_BLOCKS[(p, mt)] = []; continue
            fb = []
            for name, node, kind in _iter_blocks(tree.root_node, src):
                byline, tokens = _signature(node, src)
                if not tokens: continue
                # precompute the block's atom/op SETS once at parse time (cached),
                # so per-query scoring is set lookups, not an O(lines*atoms) rebuild
                # every time the block is scored against a new signature.
                aa = set(); oo = set()
                for d in byline.values():
                    aa |= d["atoms"]; oo |= set(d["ops"])
                fb.append({"file": rel, "name": name, "kind": kind,
                           "line": node.start_point[0] + 1, "end_line": node.end_point[0] + 1,
                           "raw": src[node.start_byte:node.end_byte].decode("utf8", "replace"),
                           "_byline": byline, "_tokens": tokens,
                           "_atoms_all": aa, "_ops_all": oo})
            _FILE_BLOCKS[(p, mt)] = fb
        blocks.extend(dict(b) for b in fb)         # shallow copies -> per-query scoring won't mutate cache
    if not blocks: return []

    # --- IDF over the block corpus (rare token = discriminating) ---
    N = len(blocks); df: Dict[str, int] = {}
    for b in blocks:
        for t in set(b["_tokens"]): df[t] = df.get(t, 0) + 1
    def idf(t): return math.log((N + 1) / (df.get(t, 0) + 1)) + 1.0

    # --- BM25 base relevance (IDF + length-normalized), query = all json terms ---
    q_atoms = set()
    for term in list(domain_keywords) + list(target_variables):
        q_atoms |= _atoms(str(term))
    query = sorted(q_atoms) + [o for o in target_operators if o]
    base = [0.0] * N
    if BM25Okapi is not None:
        bm = BM25Okapi([b["_tokens"] for b in blocks])
        base = list(bm.get_scores(query))

    # --- structural: IDF-weighted operator + fuzzy-var + proximity ---
    tvar_atoms = set(a for v in target_variables for a in _atoms(str(v)))
    tops = set(target_operators)
    tvar_list = sorted(tvar_atoms)                         # stable order for extractOne
    def struct(b):
        atoms_all = b["_atoms_all"]; ops_all = b["_ops_all"]   # precomputed at parse
        # SET-BASED: each distinct target term scores ONCE, IDF-weighted, so a big
        # function with many common terms can't beat a small one with rare ones.
        op_present = [o for o in tops if o in ops_all]
        op_score = sum(w_op * idf(o) for o in op_present)
        var_score = 0.0; matched = set()
        # EXACT first (O(1) set membership); fuzzy ONLY on the misses, via a C-level
        # extractOne with an early cutoff — the whole loop is now ~O(#target vars),
        # not O(#target vars * #atoms) of Python-level ratio calls.
        miss = []
        for ta in tvar_list:
            if ta in atoms_all:                            # exact (incl. split string keys)
                var_score += w_var * idf(ta); matched.add(ta)
            else:
                miss.append(ta)
        if miss and atoms_all:
            choices = list(atoms_all)
            for ta in miss:
                best = _best_ratio(ta, choices, var_thresh)
                if best:                                   # already >= var_thresh (or 0)
                    var_score += w_var * best * idf(ta); matched.add(ta)
        prox = 0.0                                         # op + target var on the same line, once
        if op_present and matched:
            op_set = set(op_present)
            for d in b["_byline"].values():
                if (op_set & set(d["ops"])) and (d["atoms"] & matched):
                    prox = w_prox; break
        return op_score + var_score + prox

    # per-file multiplier combining two integration-scope signals:
    #  (a) BASE-PLATFORM DOWN-WEIGHT — a file under `components/<platform>/` (light,
    #      sensor, climate, …) is the SHARED base entity, rarely the bug when a
    #      *specific integration* misbehaves. Penalise it (×base_penalty).
    #  (b) INTEGRATION-NAME BOOST — when the folder name itself matches a symptom term
    #      (folder `transmission`, complaint mentions "transmission"), the right
    #      integration is named in the query: boost it (×1.6) so it beats the 20-30
    #      look-alike integrations that merely share the domain vocabulary.
    dom_set = {k.lower() for k in domain_keywords}
    q_low = (query_text or "").lower()
    # A runtime bug ("my X is broken") lives in PRODUCTION code, essentially never in
    # a test. But test files are assert/operator-DENSE, so on a generic signature they
    # dominate the structural score (real logs showed find_bug returning
    # tests/components/history_stats/test_sensor.py for a transmission query). Crush
    # them unless the symptom itself is about tests.
    q_is_test = ("test" in q_low or "pytest" in q_low or "unit test" in q_low)
    def _is_test(rel):
        p = rel.replace("\\", "/").lower()
        return ("/tests/" in p or p.startswith("tests/")
                or os.path.basename(p).startswith(("test_", "conftest"))
                or p.endswith("_test.py"))
    def _adjust(rel):
        intg = _integration_of(rel)
        f = base_penalty if intg in _PLATFORM_DOMAINS else 1.0
        if _is_test(rel) and not q_is_test:
            f *= 0.1
        if intg:
            nm_tokens = {t for t in re.split(r"[_-]", intg) if len(t) >= 3}
            if intg in q_low or intg in dom_set or (nm_tokens & dom_set) \
               or any(t in q_low for t in nm_tokens):
                f *= 1.6
        return f
    for i, b in enumerate(blocks):
        st = struct(b)
        b["_struct"] = st
        b["score"] = round((w_bm25 * base[i] + st) * _adjust(b["file"]), 2)
    # QUALIFY on structural signal only (operator or variable hit); BM25 just RANKS
    # among qualifiers, so keyword-only matches don't flood the list.
    out = [b for b in blocks if b["_struct"] > 0]
    out.sort(key=lambda b: -b["score"])
    if rerank and query_text:                 # cross-encoder rerank (guarded, no-op offline)
        out = _ce_rerank(query_text, out, rerank_top, model=rerank_model, cache_dir=rerank_cache_dir)
    if mmr:                                    # diversity: stop one file monopolising the head
        out = _mmr_by_rank(out, mmr_lambda)
    for b in out:
        for k in ("_byline", "_tokens", "_struct"): b.pop(k, None)
    return out[:top_k] if top_k else out
