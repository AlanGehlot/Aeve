"""Generate a DEV-MEMORY corpus: batches, diffs, folders, segments.

The synthetic 10k corpus cannot test anything added by memarch -- it has no
files, no diffs and no folders. This one does. Same discipline as gen10k:

  * the QUERY register is not the RECORD register. A record says `truncated
    the trailing segment`; the question says `chopped the end off`. A query
    cannot win by sharing words with its own answer.
  * records inside one folder are deliberately CONFUSABLE -- same template,
    same subject, different object -- because "everything looks the same" is
    the condition being tested, not one to be avoided.
  * nothing about topic, folder or kind is read off this generator at
    retrieval time. The store recomputes the folder from `active_files` and
    the symbols from the diff text, exactly as it would in production.

WHAT THIS CANNOT DO. I wrote both the corpus and the questions, so it can
show whether a mechanism moves anything at all, and it cannot show that the
mechanism will move a corpus someone else wrote. The bridge terms are written
by an agent that sees only the questions, never the corpus -- that part is
clean. Treat every number from here as indicative, with n small.
"""
import json
import os
import random
import sys

#: A REAL codebase has far more symbols than events. When the symbol space is
#: small, every record collides with every other on its function name, a
#: derived supersession fires on all of them, and the benchmark measures the
#: generator instead of the system. 8 folders x 30 verbs x 4 objects.
_VERB = ["parse", "split", "read", "strip", "next", "decode", "build", "merge",
         "prune", "window", "compact", "flush", "open", "retry", "drain",
         "close", "shake", "backoff", "write", "load", "key", "collect",
         "seal", "reopen", "draw", "layout", "measure", "clip", "paint",
         "check"]
_NOUN = ["header", "segment", "token", "record", "page", "field", "frame",
         "grant", "manifest", "peer", "batch", "row"]
FOLDERS = {}
for _f in ("src/parser", "src/index", "src/net", "src/store", "src/render",
           "src/auth", "docs", "tools/build"):
    _r = random.Random(_f)
    FOLDERS[_f] = ["%s_%s" % (v, n) for v in _r.sample(_VERB, 15)
                   for n in _r.sample(_NOUN, 3)]

#: (record register, query register). The two never overlap.
EVENTS = [
    ("truncated the trailing segment", "chopped the end off"),
    ("double counted the batch total", "added things up twice"),
    ("swallowed the error on the empty case", "hid a failure when nothing came in"),
    ("mis-ordered the fields after the refactor", "put things in the wrong order"),
    ("leaked a handle on the retry path", "kept something open it should have let go"),
    ("normalised away the unicode names", "mangled foreign characters"),
    ("overwrote the cached page", "clobbered something it had saved"),
    ("stalled under concurrent writes", "froze when two things wrote at once"),
    ("rounded the timestamp to the second", "lost the fine timing detail"),
    ("dropped the last row of the page", "missed the final entry"),
    ("regressed the cold start time", "made the first run slower"),
    ("mismatched the id between two passes", "used two different names for the same thing"),
]

FIXES = [
    ("keyed on the stem instead of the filename", "changed what it names things by"),
    ("moved the cut to a corpus fraction", "stopped using a fixed number"),
    ("split the pool per channel", "kept the two searches apart"),
    ("bounded the retry with a backoff", "made it wait longer each time"),
    ("cached the window per line", "stopped recomputing the same thing"),
    ("deferred the flush to the batch end", "waited until the end to write"),
]

#: (record register, query register) -- what the event happened TO. This is
#: what makes one record distinguishable from another that shares its event,
#: and it is the half of the question a prose query has to lean on.
OBJECTS = [
    ("the trailing newline of the manifest", "the blank line at the end of the list"),
    ("the unicode surrogate pair", "the odd two-part character"),
    ("the nested include block", "the bit inside the other bit"),
    ("the empty result set", "when the search found nothing"),
    ("the second replica's clock", "the other machine's sense of time"),
    ("the cached template fragment", "the saved piece of the page"),
    ("the compressed payload header", "the front of the squashed data"),
    ("the retry counter on the socket", "the number of attempts on the connection"),
    ("the sort key of the merged run", "what it ordered the combined list by"),
    ("the trailing comma in the config", "the stray punctuation in the settings"),
    ("the symlinked vendor directory", "the shortcut folder for third-party code"),
    ("the utf-16 filename on windows", "the funny filename on the other platform"),
    ("the zero-length final chunk", "the empty last piece"),
    ("the deduplicated author list", "the list with repeats taken out"),
    ("the paginated cursor token", "the marker for the next page"),
    ("the inherited timeout setting", "the waiting time it got from its parent"),
    ("the case-folded lookup key", "the name it searched by ignoring capitals"),
    ("the partially written journal", "the half-finished write-ahead file"),
    ("the reordered import block", "the shuffled list of things it pulls in"),
    ("the stale mtime on the artefact", "the out-of-date timestamp on the built file"),
]

QUALIFIERS = [
    ("only on the second pass", "just the second time round"),
    ("under concurrent load", "when lots of things ran at once"),
    ("after the cache was warm", "once it had already been run"),
    ("in the batched path only", "only when it did many at a time"),
    ("on the smallest input", "when there was barely any data"),
]

KIND_BY_SHAPE = ["bug", "decision", "measurement", "howto", "note"]

#: GENERATOR-LOCAL. Never imported by the system: a stop list in the system
#: would be per-language and would end multilingual support. Here it only
#: stops the synthetic tags from being made of function words.
_GEN_STOP = {"the", "that", "with", "from", "into", "only", "when", "after",
             "away", "were", "been", "this", "than", "them", "over", "under",
             "once", "just", "have", "each", "onto", "some", "very", "more"}


def unified_diff(path, syms, added, removed):
    out = ["--- a/%s" % path, "+++ b/%s" % path, "@@ -1,6 +1,6 @@"]
    for s in removed:
        out.append("-    %s(ctx, opts)" % s)
    for s in added:
        out.append("+    %s(ctx, opts, strict=True)" % s)
    return "\n".join(out)


def main(outdir, n=400, nq=30, seed=11):
    rnd = random.Random(seed)
    folders = list(FOLDERS)
    recs, queries = [], []
    #: PLANTED supersessions. A derived edge is only worth measuring if the
    #: thing it is trying to find is rare -- an edge that fires on every
    #: record cannot be right or wrong about anything. 5% of records revisit
    #: an earlier record's symbol on purpose; everything else gets a fresh
    #: one, so a repeat is a signal rather than the default.
    n_super = max(4, n // 20)
    super_at = set(rnd.sample(range(n // 4, n), n_super))
    used = []          # (rid, fold, sym) in write order
    truth = {}         # rid -> the earlier rid it really supersedes

    #: A WRITE EVENT PRODUCES ONE TO THREE MEMORIES. One batch per memory
    #: makes the batch a synonym for the record: the shared metadata is never
    #: shared, `prompt_id` groups nothing, and the whole reason the batch
    #: exists goes untested.
    bno, left_in_batch, cur = 0, 0, None
    for i in range(n):
        rid = "d%04d" % (i + 1)
        if left_in_batch == 0:
            bno += 1
            left_in_batch = rnd.choice([1, 1, 2, 2, 3])
            cur = None
        if i in super_at and used:
            prev = rnd.choice(used[: max(1, len(used) // 2)])
            fold, sym = prev[1], prev[2]
            truth[rid] = prev[0]
        else:
            fold = rnd.choice(folders)
            sym = rnd.choice(FOLDERS[fold])
        if cur is None:
            files = ["%s/%s.py" % (fold, rnd.choice(["core", "util", "main",
                                                     "io"]))]
            if rnd.random() < 0.3:
                files.append("%s/helpers.py" % fold)
            cur = dict(bid="b%04d" % bno, files=files, fold=fold, ts=i + 1,
                       syms=[])
        else:
            #: the rest of the batch stays in the folder the event touched
            fold, files = cur["fold"], cur["files"]
        cur["syms"].append(sym)
        left_in_batch -= 1
        ev_r, ev_q = rnd.choice(EVENTS)
        ob_r, ob_q = rnd.choice(OBJECTS)
        fx_r, fx_q = rnd.choice(FIXES)
        ql_r, ql_q = rnd.choice(QUALIFIERS)
        kind = rnd.choice(KIND_BY_SHAPE)
        ts = i + 1

        text = "\n".join([
            "%s %s in %s, %s." % (sym.replace("_", " "), ev_r, ob_r, ql_r),
            "We %s and it stopped reproducing." % fx_r,
        ])
        calls = "\n".join([
            "read_file(path=%r)" % files[0],
            "run(cmd='pytest %s -k %s')" % (fold, sym),
        ])
        logs = "\n".join([
            "FAILED %s::test_%s - AssertionError" % (files[0], sym),
            "ran 41 tests in 2.1s, 1 failed",
        ])
        diff = unified_diff(files[0], cur["syms"], cur["syms"], cur["syms"])
        #: TAGS ARE MEANING WORDS. Sampling raw words out of the phrases
        #: produced `the the the instead stale` on a third of the corpus --
        #: unreadable on a shortlist row and worthless to a searcher. Content
        #: words only, and the stop list lives HERE, in the generator, never
        #: in the system.
        pool_w = [w for w in (ev_r + " " + ob_r + " " + fx_r).split()
                  if len(w) > 3 and w not in _GEN_STOP]
        tags = " ".join(rnd.sample(pool_w, k=min(5, len(pool_w))))

        recs.append(dict(rid=rid, fold=fold, files=files, syms=[sym], ts=ts,
                         kind=kind, text=text, calls=calls, logs=logs,
                         diff=diff, tags=tags, batch=cur["bid"],
                         ev_q=ev_q, ob_q=ob_q, fx_q=fx_q, ql_q=ql_q))
        used.append((rid, fold, sym))

    #: QUERIES. Three shapes, so the arms can be read apart:
    #:   prose   -- event + object + qualifier, no symbol, no file. The
    #:              CONTROL: the diff channel and the attributes have nothing
    #:              to bite on, so movement here would mean a leak.
    #:   symbol  -- names the function. The diff channel's case.
    #:   located -- the user is working in the folder. The attribute case.
    pool = rnd.sample(recs, nq)
    for j, r in enumerate(pool):
        shape = ["prose", "symbol", "located"][j % 3]
        if shape == "prose":
            q = "the time something %s with %s, %s" % (r["ev_q"], r["ob_q"],
                                                       r["ql_q"])
            act = []
        elif shape == "symbol":
            q = "what happened with %s and %s" % (r["syms"][0], r["ob_q"])
            act = []
        else:
            q = "the one where something %s with %s round here" % (r["ev_q"],
                                                                   r["ob_q"])
            act = r["files"]
        queries.append(dict(q=q, gold=r["rid"], shape=shape,
                            active_files=act))

    os.makedirs(outdir, exist_ok=True)
    json.dump(dict(records=recs, queries=queries, supersedes=truth),
              open(os.path.join(outdir, "dev_corpus.json"), "w"), indent=0)

    combo = {}
    for r in recs:
        combo.setdefault((r["ev_q"], r["ob_q"]), []).append(r["rid"])
    dup = sum(1 for v in combo.values() if len(v) > 1)
    amb = sum(1 for q in queries
              if len(combo.get((next(r for r in recs if r["rid"] == q["gold"])["ev_q"],
                                next(r for r in recs if r["rid"] == q["gold"])["ob_q"]), [])) > 1)
    print("%d records, %d queries -> %s" % (len(recs), len(queries), outdir))
    print("distinct symbols used: %d" % len({r["syms"][0] for r in recs}))
    print("event+object collisions: %d of %d combos" % (dup, len(combo)))
    print("queries whose event+object is not unique: %d of %d" % (amb, len(queries)))
    print("planted supersessions: %d" % len(truth))
    import collections
    bc = collections.Counter(r["batch"] for r in recs)
    print("write events: %d, memories per event %.2f (max %d)"
          % (len(bc), len(recs) / len(bc), max(bc.values())))
    bad = sum(1 for r in recs if any(w in _GEN_STOP for w in r["tags"].split()))
    print("records with a function word in tags: %d" % bad)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "dev",
         int(sys.argv[2]) if len(sys.argv) > 2 else 400,
         int(sys.argv[3]) if len(sys.argv) > 3 else 30)
