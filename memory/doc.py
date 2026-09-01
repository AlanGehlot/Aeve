"""
One definition of "the text of a memory".

Stage 1 and stage 2 disagreed about what a memory *is*, which is the deepest
reason retrieval ranked badly:

    dense vectors  : summary + tags            (vector_search.index_data)
    FTS5 index     : summary + tags + raw      (entries_fts)
    cross-encoder  : summary + tags + raw[:800] (Reranker.build_doc)

Reciprocal rank fusion assumes its inputs rank the *same* corpus, and weights
them equally - `1/(60+rank)` each. Here the dense retriever was structurally
blind to body text, so it could never recall a document on the strength of what
the document actually contained, and no amount of fusion tuning could fix that.

`Reranker.build_doc` already had the right idea, with the right comment on it:
"the summary alone carries too little signal for a semantic model to rank on."
It was applied one stage too late. Stage 2 can only rerank what stage 1
recalled.

This module is the shared definition. Everything that turns a memory row into
text imports it from here.

Two shapes, not one, because a single consumer has a budget the others do not:

    build_doc / build_embed_doc   summary + tags + body excerpt. This is the
                                  shape that must match what FTS5 indexes,
                                  because those two rankings get RRF-fused.
    build_selector_line           summary + tags only, one line, id and date
                                  prefixed. See its docstring for why the body
                                  is absent and what that costs.
"""
from __future__ import annotations

import datetime as _dt
from typing import Any, Dict

#: How much of the body each representation sees. The cross-encoder has a hard
#: 512-token limit, so it takes the short view; the embedder can afford more.
RERANK_EXCERPT_CHARS = 800
EMBED_EXCERPT_CHARS = 2000

#: Bump whenever a builder here changes the text it emits. Cached vectors are
#: keyed by it (semantic_prefilter._sig), so a change re-embeds instead of
#: ranking a fresh query against documents built by the OLD definition — a cache
#: that is half one corpus and half another looks perfectly healthy and ranks
#: badly, which is the same class of bug this module exists to close.
SCHEMA_VERSION = "2"


def build_doc(data: Dict[str, Any], excerpt_chars: int = RERANK_EXCERPT_CHARS) -> str:
    """
    Retrieval text for one memory row.

    `data` needs "summary", "tags" (list or space-joined string) and
    "raw_content"; anything missing is simply skipped.
    """
    summary = (data.get("summary") or "").strip()

    tags = data.get("tags") or []
    if isinstance(tags, str):
        tags_str = tags.strip()
    else:
        tags_str = " ".join(str(t) for t in tags if str(t).strip())

    raw = (data.get("raw_content") or "")[:excerpt_chars].strip()

    return " ".join(p for p in (summary, tags_str, raw) if p).strip()


def build_embed_doc(data: Dict[str, Any]) -> str:
    """
    The text that goes into a vector index — FAISS in pipeline.py, and the
    optional prefilter in semantic_prefilter.py.

    Both dense rankings are fused with the FTS5 ranking by RRF, and RRF assumes
    its inputs rank the same corpus. So a caller that feeds this a row WITHOUT
    "raw_content" is not merely giving the embedder less to work with: it is
    quietly restoring the mismatch described at the top of this file. Rows for
    an embedding pass must be fetched with the body included
    (sqlite_store.list_summaries(raw_chars=EMBED_EXCERPT_CHARS)).
    """
    return build_doc(data, excerpt_chars=EMBED_EXCERPT_CHARS)


def format_stamp(ts: Any) -> str:
    """A compact, orderable stamp. Minute precision so two tasks in the same
    session still sort; select.py's explicit chronology line handles ties beyond
    that."""
    try:
        return _dt.datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError, OverflowError):
        return "undated"


def build_selector_line(entry: Dict[str, Any]) -> str:
    """
    One memory as a single line of select.py's LLM-selector prompt.

    This is the one builder here that leaves the body out, and it is a budget
    rather than a preference: below memory_full_scan_max (800) select.py hands
    EVERY summary to the model, so a 2000-char excerpt per row would take that
    prompt from roughly 26k tokens to roughly 400k and the full-scan path — the
    entire reason that module exists — would stop fitting in a cheap model.

    What that costs is bounded, and it is deliberately NOT the RRF problem this
    module was written for: the selector is not one of the fused rankings. It
    only picks from candidates something else already recalled, so a narrower
    view here cannot make a memory unreachable, it can only make the final cut
    less informed. The recall-side builders above are the ones that must agree
    with FTS5, and they do.
    """
    tags = entry.get("tags") or []
    tags_str = " ".join(tags) if isinstance(tags, list) else str(tags)
    line = (entry.get("summary") or "").strip().replace("\n", " ")
    date = format_stamp(entry.get("created_at"))
    return (f"{entry['id']} [{date}]: {line}"
            + (f"  [{tags_str}]" if tags_str else ""))
