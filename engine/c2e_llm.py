"""c2e_llm — ask a model ONE question per case: which NAMES relate to this?

WHY NAMES AND NOT LINES

The candidate list is ~4,300 lines, about 55,000 tokens -- too big to send and
the wrong thing to send anyway. The same scope holds ~1,400 distinct
identifiers, roughly 8,000 tokens, and the discrimination lives in those: 263
of them occur on exactly ONE line, so naming one names the line.

So the model sees the complaint and the vocabulary. One call. It never sees
the source, so it cannot invent a location -- whatever it returns is
intersected with the real scope vocabulary before it is allowed to matter.

AND IT RE-WEIGHTS, IT DOES NOT GATE

The reply raises the `landed` weight of names it picks. Nothing is admitted or
removed, so presence cannot fall: with no model, no reply, or a wrong reply,
the candidate set is exactly what it is today. That keeps the property worth
keeping -- the web is a dict lookup that works with no model at all.

    python c2e_llm.py dump  <corpus> --cases cases.json --out logs/names
    python c2e_llm.py ask   <corpus> --cases cases.json --out logs/names \\
                            --model qwen2.5-coder:7b
    python c2e_web.py <corpus> --cases cases.json --select --score \\
                            --hop 0.5 --llm logs/names.reply.json
"""
import argparse
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import c2e_web as W                                           # noqa: E402
import c2e_terms                                              # noqa: E402

INSTRUCTION = """\
You are helping locate a bug in a codebase from a user's report.

WHAT HAS ALREADY HAPPENED
  The user's report named a component, and the search was restricted to that
  component's files. Candidate lines were retrieved from those files. Every
  distinct identifier appearing on those lines was collected. An embedding
  model then ranked that collection by similarity to the report and kept only
  the closest ones.

  Everything below THE SHORTLIST is what survived that ranking. It is not the
  component's whole vocabulary, and it is not the whole codebase -- it is
  already narrowed. Every name in it appears on at least one candidate line,
  so any name you choose is a name that exists in the code being searched.

WHAT YOU ARE ASKED
  Narrow it further. Return the names most likely to appear ON THE BUGGY LINE
  ITSELF -- not merely related to the feature, but the identifiers you would
  expect to read on the exact line that is wrong.

HOW TO THINK ABOUT IT
  The report describes an EFFECT the user can see. The bug is a small edit to
  a single line: a comparison flipped, a boundary off by one, a wrong
  dictionary key, a missing await, an exception of the wrong type, a returned
  value inverted. Nobody has told you which kind it is -- infer it from the
  effect, then decide which of these names would sit on such a line.

  A name that merely belongs to the feature is weak evidence. A name that
  would be READ OR WRITTEN by the specific operation the user describes is
  strong evidence. Prefer specific names over generic ones. Ignore names that
  only appear in tests -- the defect is in the implementation.

REPLY WITH JSON ONLY, nothing before or after:
  {"likely": ["name1", "name2", ...]}
Best first. Choose only from the shortlist.
"""


def build_prompt(payload):
    """The instruction, then the data, each part quoted and labelled.

    No counts anywhere. An earlier version wrote "around nine hundred names"
    into the instruction, which was true for one case and false for the other
    nineteen -- the pools range from a hundred lines to most of the corpus.
    A number the model cannot verify and that is usually wrong is worse than
    no number, so the instruction describes the STAGES and the data speaks for
    its own size.
    """
    parts = [INSTRUCTION, "", "THE USER'S REPORT", f'"{payload["symptom"]}"', ""]
    if payload.get("component"):
        parts += ["THE COMPONENT THEY NAMED", f'"{payload["component"]}"', ""]
    parts += ["THE SHORTLIST",
              json.dumps(payload["names"], ensure_ascii=False)]
    return "\n".join(parts)


def pool_names(web, symptom, cap=2000, hop=0.5):
    """GENERATE THE LINES FIRST, THEN TAKE THE NAMES OUT OF THEM.

    The first version of this took every identifier in the scope's files --
    the component's whole vocabulary, whether or not any of it ever reached a
    candidate. That is the wrong set. Boosting a name that appears on no
    candidate line reorders nothing, and the model spends its attention on
    vocabulary the retrieval already rejected.

    So the pipeline is:

        symptom -> scope -> LANDED tokens -> the candidate LINES
                -> the distinct names ON THOSE LINES  -> the model

    Every name handed over is therefore guaranteed to sit on at least one line
    the run will rank, so raising its weight actually moves the list.

    Returned rarest-first: a name on one candidate line picks that line out
    exactly, a name on five hundred cannot pick out anything.
    """
    words = W.english_words(symptom)
    only, named = web.scope_of(words, symptom=symptom)
    landed = web.land_english(words, only=only or None, hop=hop)
    seen, n_lines = {}, 0
    for fi, _li, seq in web.lines:
        if only and fi not in only:
            continue
        if seq[0] in ("import", "from", "class"):
            continue
        if not any(t in landed for t in set(seq)):
            continue                       # not a candidate: not our business
        n_lines += 1
        for t in set(seq):
            if W.tok_class(t) == "ident" and len(t) > 2:
                seen[t] = seen.get(t, 0) + 1
    names = sorted(seen, key=lambda t: (seen[t], t))
    return names[:cap], sorted(named), (len(only) or len(web.files)), n_lines


_SRC_CACHE = {}


def _src(path):
    if path not in _SRC_CACHE:
        try:
            _SRC_CACHE[path] = open(path, encoding="utf-8",
                                    errors="replace").read().splitlines()
        except Exception:                                     # noqa: BLE001
            _SRC_CACHE[path] = []
    return _SRC_CACHE[path]


_ENC_CACHE = {}


def _enclosing(path):
    """line index -> the name of the def/class it sits inside.

    WITHOUT THIS, EVERY `return False` IN THE SCOPE IS THE SAME STRING.

    Identical strings get identical vectors and therefore identical scores, so
    an embedder cannot separate the two hundred `return False` lines in a large
    component -- they all tie, at whatever rank the string happens to earn. The
    enclosing name is the cheapest thing that makes them distinct, and it is
    also the most informative: `is_forking` `return False` reads differently
    from `_is_bound_method` `return False`, which is exactly the distinction
    the symptom is trying to express.
    """
    if path in _ENC_CACHE:
        return _ENC_CACHE[path]
    stack, out = [], {}
    for i, ln in enumerate(_src(path)):
        s = ln.strip()
        if s.startswith(("def ", "async def ", "class ")):
            ind = len(ln) - len(ln.lstrip())
            while stack and stack[-1][0] >= ind:
                stack.pop()
            nm = s.split("(")[0].split(":")[0].split()[-1]
            stack.append((ind, nm))
        elif s and stack:
            ind = len(ln) - len(ln.lstrip())
            while stack and stack[-1][0] >= ind:
                stack.pop()
        out[i] = stack[-1][1] if stack else ""
    _ENC_CACHE[path] = out
    return out


def pool_lines(web, symptom, hop=0.5, max_chars=200):
    """THE CANDIDATE LINES THEMSELVES, NOT THE NAMES TAKEN OUT OF THEM.

    `pool_names` generated these lines and then threw them away, handing on
    only the distinct identifiers. That discards nearly everything an encoder
    can use. A bare `errindex` is one to three tokens with no neighbours: it
    does not say whether the name is read, written, compared, or indexed with,
    so "off by one" has nothing to be similar TO. The line says all of it:

        snmp/helpers.py  get_index    if errindex <= len(restable):

    which is code, which is what a code encoder was trained on.

    Same pool, same order, same scope as `pool_names` -- only the unit changes.
    """
    words = W.english_words(symptom)
    only, named = web.scope_of(words, symptom=symptom)
    landed = web.land_english(words, only=only or None, hop=hop)
    rows = []
    for fi, li, seq in web.lines:
        if only and fi not in only:
            continue
        if seq[0] in ("import", "from", "class"):
            continue
        if not any(t in landed for t in set(seq)):
            continue
        path = web.files[fi]
        src = _src(path)
        if li >= len(src):
            continue
        text = src[li].strip()[:max_chars]
        if not text:
            continue
        rows.append((fi, li, os.path.basename(path),
                     _enclosing(path).get(li, ""), text))
    return rows, sorted(named), (len(only) or len(web.files))


def doc_of(row):
    """The string that gets embedded. File, enclosing name, then the code."""
    _fi, _li, base, enc, text = row
    head = f"{base[:-3] if base.endswith('.py') else base} {enc}".strip()
    return f"{head}  {text}" if head else text


def payloads(web, cases, style, cap):
    out = []
    for c in cases:
        sym = (c.get("symptoms", {}) or {}).get(style) or c.get("symptom") or ""
        if not sym:
            continue
        names, named, nfiles, nlines = pool_names(web, sym, cap)
        out.append({
            "id": c.get("qname") or c.get("file"),
            "symptom": sym,
            "component": " ".join(named) or None,
            "files_in_scope": nfiles,
            "candidate_lines": nlines,
            "names": names,
        })
    return out


def ask_ollama(model, payload):
    prompt = build_prompt(payload)
    try:
        r = subprocess.run(["ollama", "run", model],
                           input=prompt, capture_output=True, text=True,
                           timeout=300)
    except Exception as e:                                    # noqa: BLE001
        return None, f"{type(e).__name__}: {e}"
    txt = (r.stdout or "").strip()
    a, b = txt.find("{"), txt.rfind("}")
    if a < 0 or b < a:
        return None, txt[:200] or (r.stderr or "")[:200]
    try:
        return json.loads(txt[a:b + 1]).get("likely", []), None
    except Exception as e:                                    # noqa: BLE001
        return None, f"unparsable: {e}"


def embed_rank(model_dir, pl, keep=25):
    """RANK THE NAMES BY DISTANCE TO THE COMPLAINT.

    jina-code is an embedder, not a generative model -- there is no `ollama
    run` for it and it cannot reply with JSON. So instead of asking which
    names relate to the symptom, measure it: one vector for the complaint, one
    for each name, rank by cosine.

    Cheaper than the generative path and deterministic. The names are embedded
    ONCE for the whole run -- the union across cases -- because a name's vector
    does not depend on which case is asking. Per case it is then a dot product.

    Output is the same {case: [names]} the `ask` path writes, so `--llm`
    downstream cannot tell which produced it.
    """
    try:
        from sentence_transformers import SentenceTransformer
        import numpy as np
    except Exception as e:                                    # noqa: BLE001
        print(f"  !! sentence-transformers unavailable ({type(e).__name__}: {e})")
        print("     pip install sentence-transformers  (or use `ask` with ollama)")
        return None
    print(f"  loading {model_dir}")
    try:
        m = SentenceTransformer(model_dir, trust_remote_code=True)
    except Exception as e:                                    # noqa: BLE001
        print(f"  !! could not load model: {type(e).__name__}: {e}")
        return None

    import hashlib, time
    vocab = sorted({n for p in pl for n in p["names"]})
    # A bare identifier is not a sentence. Splitting it into its words is what
    # the seam already does, and it is what makes `maxlinelen1` mean anything
    # to a text encoder.
    texts = [" ".join(W.split_ident(n)) or n for n in vocab]

    # CACHE THE VECTORS. A name's embedding does not depend on the query, the
    # case, or the run -- only on the name. Embedding 13,000 of them on CPU
    # takes minutes, and doing it again on every invocation is pure waste.
    here = os.path.dirname(os.path.abspath(__file__))
    key = hashlib.sha1(("\n".join(vocab) + "|" + model_dir).encode()).hexdigest()[:16]
    cpath = os.path.join(here, f".c2e_emb_{key}.npy")
    if os.path.exists(cpath):
        V = np.load(cpath)
        print(f"  embedding cache HIT ({len(vocab):,} names, {cpath})")
    else:
        print(f"  embedding {len(vocab):,} names on CPU -- this is the slow part,"
              f" once. Progress below.", flush=True)
        t0, out, B = time.time(), [], 128
        for i in range(0, len(texts), B):
            out.append(m.encode(texts[i:i + B], batch_size=B,
                                normalize_embeddings=True,
                                show_progress_bar=False))
            done = min(i + B, len(texts))
            el = time.time() - t0
            eta = el / done * (len(texts) - done)
            print(f"    {done:,}/{len(texts):,}  {el:.0f}s elapsed, "
                  f"~{eta:.0f}s left", flush=True)
        V = np.vstack(out)
        try:
            np.save(cpath, V)
            print(f"  cached vectors -> {cpath}")
        except Exception as e:                                # noqa: BLE001
            print(f"  (not cached: {e})")
    pos = {n: i for i, n in enumerate(vocab)}

    reply = {}
    for p in pl:
        q = m.encode([p["symptom"]], normalize_embeddings=True)[0]
        idx = [pos[n] for n in p["names"]]
        sims = V[idx] @ q
        order = np.argsort(-sims)[:keep]
        got = [p["names"][int(i)] for i in order]
        reply[p["id"]] = got
        print(f"  {str(p['id'])[:38]:40s} {got[:6]}")
    return reply


def embed_rank_lines(model_dir, web, cases, style, keep=25, hop=0.5,
                     dims=None, threads=None, budget=16384, out_path=None,
                     max_lines=20000):
    """RANK THE CANDIDATE LINES, on the CPU, in int8.

    Three separate things make this affordable, and none of them is a shortcut
    that costs recall -- the FULL pool is ranked, there is no gate:

      int8      the matmuls run in int8 (`c2e_embed.Encoder`), which is ~4x
                less memory traffic on a memory-bound CPU encoder
      AVX2      MLAS dispatches int8 kernels on the widest ISA the chip has;
                `c2e_embed.isa()` prints what it actually got
      batching  rows sorted by length and batched by PADDED TOKEN BUDGET, so a
                200-token line never pads a batch of 4-token lines

    The document side is embedded ONCE for the whole run -- a line's vector
    depends on the line, not on which symptom is asking -- and cached to disk
    keyed on the exact set of documents. Per case it is then one dot product
    against a slice, which is microseconds.
    """
    import hashlib
    import time
    try:
        import numpy as np
        import c2e_embed
    except Exception as e:                                    # noqa: BLE001
        print(f"  !! {type(e).__name__}: {e}")
        return None, None

    # ---- build every case's pool first, so the corpus side is embedded once
    pools, order, skipped = {}, [], []
    for c in cases:
        sym = (c.get("symptoms", {}) or {}).get(style) or c.get("symptom") or ""
        if not sym:
            continue
        cid = c.get("qname") or c.get("file")
        rows, named, nfiles = pool_lines(web, sym, hop=hop)
        # A POOL THIS SIZE IS A SCOPE FAILURE, NOT AN EMBEDDING PROBLEM.
        #
        # Embedding is linear in the pool, so one case whose component did not
        # resolve -- 10,079 files, 791,813 lines, the whole repository -- costs
        # more than every correctly scoped case put together. Silently
        # embedding it would hide the bug behind an hour of progress bar, and
        # truncating it would quietly lower the ceiling. So it is refused, by
        # name, and the run continues with the cases that scoped.
        if len(rows) > max_lines:
            skipped.append((cid, len(rows), nfiles))
            print(f"  {str(cid)[:38]:40s} {len(rows):9,} lines "
                  f"({nfiles:,} files) -- SKIPPED, scope did not resolve")
            continue
        pools[cid] = (sym, rows, " ".join(named) or None, nfiles)
        order.append(cid)
        print(f"  {str(cid)[:38]:40s} {len(rows):9,} candidate lines"
              f"  ({nfiles} files in scope)")

    docs, pos = [], {}
    for cid in order:
        for r in pools[cid][1]:
            k = (r[0], r[1])
            if k not in pos:
                pos[k] = len(docs)
                docs.append(doc_of(r))
    if not docs:
        print("  !! no candidate lines in any case")
        return None, None

    if skipped:
        big = sum(n for _c, n, _f in skipped)
        print(f"\n  {len(skipped)} case(s) skipped, {big:,} lines between them"
              f" -- raise --max-lines to force, but the scope is the bug:")
        for cid, n, nf in skipped:
            print(f"      {str(cid)[:44]:46s} {n:9,} lines  {nf:,} files")

    print(f"\n  {len(docs):,} distinct lines to embed "
          f"({sum(len(pools[c][1]) for c in order):,} across cases, "
          f"deduplicated)")
    print(f"  CPU ISA : {c2e_embed.isa()}")

    here = os.path.dirname(os.path.abspath(__file__))
    key = hashlib.sha1(("\n".join(docs) + f"|{model_dir}|{dims}")
                       .encode("utf-8", "replace")).hexdigest()[:16]
    cpath = os.path.join(here, f".c2e_lines_{key}.npy")

    enc = None
    if os.path.exists(cpath):
        V = c2e_embed.dequantise(np.load(cpath), np)
        print(f"  vector cache HIT -> {cpath}")
    else:
        t0 = time.time()
        enc = c2e_embed.Encoder(model_dir, dims=dims, threads=threads)
        print(f"  backend : {enc.backend}, {enc.threads} threads, "
              f"{os.path.basename(enc.path)}  "
              f"(loaded in {time.time() - t0:.1f}s)")
        V = enc.encode(docs, budget=budget, desc="lines")
        try:
            np.save(cpath, c2e_embed.quantise_store(V, np))
            print(f"  cached int8 vectors -> {cpath} "
                  f"({V.shape[0] * V.shape[1] // 1024:,} KB)")
        except Exception as e:                                # noqa: BLE001
            print(f"  (not cached: {e})")

    if enc is None:
        enc = c2e_embed.Encoder(model_dir, dims=dims, threads=threads)
    qs = enc.encode([pools[c][0] for c in order], desc="queries",
                    progress=False)

    reply, lines_out = {}, {}
    for qi, cid in enumerate(order):
        sym, rows, comp, _nf = pools[cid]
        idx = np.array([pos[(r[0], r[1])] for r in rows])
        sims = V[idx] @ qs[qi]
        top = np.argsort(-sims)[:keep]
        lines_out[cid] = [
            {"score": round(float(sims[i]), 4),
             "file": rows[i][2], "line": rows[i][1] + 1,
             "def": rows[i][3], "text": rows[i][4]} for i in top]
        # The names on the winning lines, best-line-first: this keeps the
        # {case: [names]} contract the `--llm` reweighting downstream expects,
        # while the SELECTION that produced them was made on whole lines.
        seen, names = set(), []
        for i in top:
            for t in W._TOK.finditer(rows[i][4]):
                if t.lastgroup == "name":
                    n = t.group().lower()
                    if len(n) > 2 and n not in seen:
                        seen.add(n)
                        names.append(n)
        reply[cid] = names
        best = lines_out[cid][0] if lines_out[cid] else {}
        print(f"  {str(cid)[:38]:40s} {best.get('score', 0):.3f} "
              f"{best.get('def', '')}: {str(best.get('text', ''))[:52]}")

    if out_path:
        json.dump(lines_out, open(out_path + ".lines.json", "w",
                                  encoding="utf-8"), indent=1)
        print(f"  wrote {out_path}.lines.json")
    return reply, lines_out


def load_web(root):
    import hashlib
    files = c2e_terms.source_files(root, skip_tests=True)
    sigs = []
    for f in files:
        try:
            raw = open(f, encoding="utf-8", errors="replace").read()
        except Exception:                                     # noqa: BLE001
            continue
        sigs.append(f"{f}|{hashlib.sha1(raw.encode('utf-8','replace')).hexdigest()[:16]}")
    sig = hashlib.sha1("\n".join(sigs).encode()).hexdigest()[:16]
    here = os.path.dirname(os.path.abspath(__file__))
    cache = os.path.join(here, f".c2e_dict_{W.SCHEMA}_{sig}.pkl")
    if os.path.exists(cache):
        print(f"  dictionary cache HIT ({sig})")
        return W.Web.load(cache)
    print("  building dictionary (no cache for this corpus yet)")
    web = W.Web().build(files, cooc=False, token_scope=False)
    try:
        web.save(cache)
    except Exception:                                         # noqa: BLE001
        pass
    return web


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=("dump", "ask", "embed", "pipe"))
    ap.add_argument("root")
    ap.add_argument("--cases", required=True)
    ap.add_argument("--style", default="vague")
    ap.add_argument("--out", default="logs/names")
    ap.add_argument("--cap", type=int, default=2000)
    ap.add_argument("--model", default="qwen2.5-coder:7b",
                    help="ollama tag for `ask`, or a local "
                         "sentence-transformers dir for `embed`")
    ap.add_argument("--keep", type=int, default=25,
                    help="embed: how many nearest names to keep")
    ap.add_argument("--shortlist", type=int, default=150,
                    help="pipe: how many names jina hands the model")
    ap.add_argument("--llm-model", default="qwen2.5-coder:7b",
                    dest="llm_model", help="pipe: the generative model")
    ap.add_argument("--unit", choices=("lines", "names"), default="lines",
                    help="embed: what to rank. `lines` is the default -- a "
                         "bare identifier carries no context an encoder can "
                         "use. `names` is the old behaviour, kept to compare.")
    ap.add_argument("--dims", type=int, default=None,
                    help="embed: Matryoshka truncation (128 or 256 keeps "
                         "ranking quality at a quarter of the storage)")
    ap.add_argument("--threads", type=int, default=None,
                    help="embed: intra-op threads (default: physical cores)")
    ap.add_argument("--budget", type=int, default=16384,
                    help="embed: PADDED TOKENS per batch, not rows")
    ap.add_argument("--max-lines", type=int, default=20000, dest="max_lines",
                    help="embed: refuse a case whose pool exceeds this. A "
                         "pool of 800,000 lines means the component did not "
                         "resolve; embedding it hides that behind an hour of "
                         "progress bar.")
    a = ap.parse_args()

    web = load_web(a.root)
    cases = json.load(open(a.cases, encoding="utf-8"))
    if isinstance(cases, dict):
        cases = cases.get("cases", cases)
    pl = payloads(web, cases, a.style, a.cap)

    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    json.dump(pl, open(a.out + ".json", "w", encoding="utf-8"), indent=1)
    with open(a.out + ".log", "w", encoding="utf-8") as fh:
        fh.write(INSTRUCTION + "\n")
        for p in pl:
            fh.write("\n" + "=" * 74 + "\n")
            fh.write(f"# {p['id']}\n")
            fh.write(f"symptom   : {p['symptom']}\n")
            fh.write(f"component : {p['component']}  ({p['files_in_scope']} files)\n")
            fh.write(f"lines     : {p['candidate_lines']} candidates generated\n")
            fh.write(f"names     : {len(p['names'])} distinct, taken FROM those lines\n")
            fh.write(json.dumps({"symptom": p["symptom"],
                                 "component": p["component"],
                                 "names": p["names"]}, ensure_ascii=False))
            fh.write("\n")
    tot = sum(len(p["names"]) for p in pl)
    ln = sum(p["candidate_lines"] for p in pl)
    print(f"  {len(pl)} case(s): {ln:,} candidate LINES generated, "
          f"{tot:,} distinct names taken from them "
          f"({tot // max(1, len(pl)):,} per case)")
    print(f"  wrote {a.out}.json and {a.out}.log")

    if a.cmd == "pipe":
        # JINA SHORTLISTS, THE MODEL REASONS. Two different jobs.
        #
        # jina-code is a bi-encoder: it measures similarity, it cannot infer
        # "out by one implies a boundary comparison". What it CAN do is cut
        # ~900 names to the ~150 nearest the report, cheaply and
        # deterministically. That is the only shortlist before the model.
        short = embed_rank(a.model, pl, keep=a.shortlist)
        if short is None:
            return 1
        reply = {}
        for p in pl:
            p2 = dict(p, names=short.get(p["id"], p["names"]))
            got, err = ask_ollama(a.llm_model, p2)
            if got is None:
                print(f"  {str(p['id'])[:38]:40s} FAILED: {err}")
                continue
            keep = [n for n in got if n in set(p2["names"])]
            reply[p["id"]] = keep
            print(f"  {str(p['id'])[:38]:40s} {len(p2['names'])} in -> {keep[:8]}")
        json.dump(reply, open(a.out + ".reply.json", "w", encoding="utf-8"),
                  indent=1)
        print(f"  wrote {a.out}.reply.json")
        return 0

    if a.cmd == "embed":
        if a.unit == "lines":
            reply, _ = embed_rank_lines(
                a.model, web, cases, a.style, keep=a.keep, dims=a.dims,
                threads=a.threads, budget=a.budget, out_path=a.out,
                max_lines=a.max_lines)
            if reply is not None:
                json.dump(reply, open(a.out + ".reply.json", "w",
                                      encoding="utf-8"), indent=1)
                print(f"  wrote {a.out}.reply.json")
            return 0
        reply = embed_rank(a.model, pl, keep=a.keep)
        if reply is not None:
            json.dump(reply, open(a.out + ".reply.json", "w", encoding="utf-8"),
                      indent=1)
            print(f"  wrote {a.out}.reply.json")
        return 0

    if a.cmd == "ask":
        reply = {}
        for p in pl:
            got, err = ask_ollama(a.model, p)
            if got is None:
                print(f"  {p['id'][:40]:42s} FAILED: {err}")
                continue
            keep = [n for n in got if n in set(p["names"])]
            reply[p["id"]] = keep
            print(f"  {p['id'][:40]:42s} {len(got)} back, {len(keep)} real: {keep[:8]}")
        json.dump(reply, open(a.out + ".reply.json", "w", encoding="utf-8"),
                  indent=1)
        print(f"  wrote {a.out}.reply.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
