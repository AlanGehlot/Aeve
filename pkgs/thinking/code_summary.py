"""
code_summary.py — deterministic, LLM-free per-function keyword summaries (TF-IDF).

The funnel embeds these ~8-keyword *navigation* summaries instead of raw function
bodies, so the launch cache builds fast (little text to embed) and query-time routing
stays cheap. This is a NAVIGATOR, not an explainer: it only needs enough signal to
route the search to the right domain, so a millisecond keyword extractor beats an LLM
summary or a full-body embedding.

No model and no tree-sitter dependency at runtime — identifiers are harvested by
regex and split on camelCase/snake_case (the same atomisation `canonical_diff`
uses), then scored by TF-IDF over the function corpus. Fully offline and testable.

  def meow():
      auth_token = headers.get("token")
      if not auth_token:
          socket.close()
  -> ["auth", "token", "headers", "socket", "close", "meow"]
"""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Dict, List

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CAMEL_RE = re.compile(r"[a-z]+|[A-Z][a-z]*|[0-9]+")

# Language keywords / declarations / primitive types + a few ubiquitous builtins that
# carry no DOMAIN signal. Deliberately lean: TF-IDF already suppresses tokens that
# appear in every function, so we only hard-drop syntax, never borderline domain verbs
# (add/remove/send/handle/…), which a stoplist has no business deciding are noise.
_STOP = frozenset("""
if elif else for while do return yield break continue pass switch case default goto
def class lambda fn func function struct enum union type interface trait impl
import from as with using include require namespace package module export
try catch except finally throw throws raise assert defer
public private protected static const final let var val mut extern inline virtual
none true false null nil void undefined not and xor nor
int str bool float double char long short byte uint int8 int16 int32 int64 usize isize
self cls this super base
print println echo len range super new delete sizeof typeof instanceof
""".split())


def _atoms(ident: str) -> List[str]:
    """A single identifier -> its lowercase atoms (whole + snake pieces + camel pieces),
    each length>=3. Mirrors canonical_diff._ident_tokens so ranking and summaries agree."""
    out: List[str] = []
    wl = ident.lower()
    if len(wl) >= 3:
        out.append(wl)
    for p in wl.split("_"):
        if len(p) >= 3:
            out.append(p)
    for p in _CAMEL_RE.findall(ident):
        pl = p.lower()
        if len(pl) >= 3 and pl != wl:
            out.append(pl)
    return out


def function_tokens(raw: str) -> List[str]:
    """Domain identifier atoms in a function body (stopwords and pure digits removed).
    A list (not a set) so term frequency is preserved for TF-IDF."""
    toks: List[str] = []
    for ident in _IDENT_RE.findall(raw or ""):
        for a in _atoms(ident):
            if a not in _STOP and not a.isdigit():
                toks.append(a)
    return toks


def summarize_corpus(functions: List[Dict], top_k: int = 8) -> List[List[str]]:
    """functions: [{'raw': str, ...}] (order preserved). Returns a top-k keyword list
    per function, scored by TF-IDF over the whole corpus. A rare, function-specific
    identifier outranks one that appears everywhere."""
    tokenized = [function_tokens(f.get("raw", "")) for f in functions]
    n_docs = max(1, len(tokenized))
    df: Dict[str, int] = {}
    for toks in tokenized:
        for t in set(toks):
            df[t] = df.get(t, 0) + 1
    out: List[List[str]] = []
    for toks in tokenized:
        if not toks:
            out.append([])
            continue
        tf = Counter(toks)
        total = len(toks)
        scored = []
        for t, c in tf.items():
            idf = math.log((n_docs + 1) / (df.get(t, 0) + 1)) + 1.0   # smoothed idf
            scored.append((t, (c / total) * idf))
        scored.sort(key=lambda x: (-x[1], x[0]))          # score desc, then stable a-z
        out.append([t for t, _ in scored[:top_k]])
    return out


def summarize_files(functions: List[Dict], func_summaries: List[List[str]],
                    top_k: int = 12) -> Dict[str, List[str]]:
    """Layer-1 file summaries: aggregate each file's function keywords by frequency."""
    by_file: Dict[str, Counter] = {}
    for f, kws in zip(functions, func_summaries):
        by_file.setdefault(f.get("file", ""), Counter()).update(kws)
    return {rel: [w for w, _ in c.most_common(top_k)] for rel, c in by_file.items()}


def summary_text(keywords: List[str]) -> str:
    """The string handed to the embedder for a summary node."""
    return " ".join(keywords)


def repo_identifier_set(functions: List[Dict]) -> set:
    """Every domain identifier atom present anywhere in the corpus — the vocabulary a
    synonym expansion is filtered against (a candidate not in here is not in the code,
    so it is noise). Cheap: reuses function_tokens."""
    vocab: set = set()
    for f in functions:
        vocab.update(function_tokens(f.get("raw", "")))
    return vocab
