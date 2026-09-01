"""
Memory retrieval — the HARD set, and the paradigm comparison.

Two questions the easy benchmark never asked:

1. How does retrieval hold up on the queries people ACTUALLY type — foggy,
   referential ("do that again"), temporal ("the first one"), negation
   ("not the token fix, the other security one"), and near-zero-overlap
   paraphrase — rather than tidy keyword queries?

2. Where does Aeve's split memory (working memory = recent verbatim turns;
   long-term = distilled summaries retrieved by similarity, EXCLUDING the
   current conversation) structurally DIVERGE from what everyone else does:
   stuff the whole conversation into the context window every turn?

The second question does not need the ML models (which this sandbox can't
download) — it is about REACHABILITY: can a paradigm access a target at all,
before any ranking. That is computed exactly here. The ranking floor is FTS5
(no ML); run bench_memory_eval.py on a machine with the models for the dense
numbers. The selector (stage 3) is stubbed — this measures RECALL, the ceiling
on any selector.

Paradigm model
--------------
Each query is asked from a `current_conv` (the conversation the user is in).

  Aeve working memory : the last W_WORKING targets of current_conv, verbatim.
                        Older turns in the SAME conversation are elided to a
                        "N messages not shown" note (memory/conversation._fit).
  Aeve long-term      : any target in the project, EXCLUDING current_conv
                        (core.py passes exclude_conversation_id), ranked by
                        retrieval. So Aeve reaches OTHER conversations but not
                        its own older turns.
  Full-chat (others)  : the current_conv only, within a context window
                        (infinite = "send everything"; finite = a real limit).
                        Nothing from other conversations, ever.

The interesting cells are the disagreements:
  * Aeve LOSES  : full-chat reaches it, Aeve does not  -> a same-conversation
                  OLD detail: elided from working memory AND excluded from
                  long-term. The gap in the split design.
  * Aeve WINS   : Aeve reaches it, full-chat cannot     -> cross-conversation /
                  cross-session recall, and anything past the context window.
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import logging
logging.disable(logging.INFO)

import bench_memory_eval as base   # reuse the corpus + guards (stubs litellm)

PROJECT = base.PROJECT
W_WORKING = 2        # targets kept verbatim in working memory per conversation
FULLCHAT_FINITE = 6  # a real context window, in "targets" (~a few turns each)


# --------------------------------------------------------------------------- #
# Hard queries. Each: (text, target_key, acceptable_keys, category, conv_mode)
#   conv_mode: "same"  -> asked from the target's own conversation
#              "other" -> asked from a DIFFERENT conversation (cross-convo)
#              "oldsame" -> asked from the target's conversation, but the target
#                           is the OLDEST there (the same-conversation-old edge)
# acceptable_keys: the set that counts as a hit (foggy queries have several).
# --------------------------------------------------------------------------- #
Q = []
def q(text, target, acceptable, cat, mode):
    Q.append((text, target, set(acceptable), cat, mode))

# -- referential / anaphora: "do what you did" -----------------------------
q("do that again", "redact", ["redact"], "referential", "same")
q("redo the last thing we did here", "token", ["token"], "referential", "same")
q("same fix as before, apply it to the new file", "crlf", ["crlf"], "referential", "same")
q("can you repeat what you just did", "drift", ["drift"], "referential", "same")

# -- referential to an OLD turn in the SAME conversation (the edge) ---------
q("undo and redo the very first thing we did in this chat", "faiss_lock",
  ["faiss_lock"], "referential_old", "oldsame")
q("that thing from way earlier in this same conversation", "bash_exit",
  ["bash_exit"], "referential_old", "oldsame")

# -- cross-conversation: target lives in another chat ----------------------
q("the CRLF fix we did in a different chat", "crlf", ["crlf"], "cross_conversation", "other")
q("port over the shell security fix from the other session", "shell_brace",
  ["shell_brace"], "cross_conversation", "other")
q("what did we decide about the database locking in that earlier project",
  "wal", ["wal"], "cross_conversation", "other")

# -- foggy / vague (ambiguous; several acceptable) -------------------------
q("that annoying file thing", "crlf", ["crlf", "workspace", "drift"], "foggy", "other")
q("the memory bug", "faiss_lock",
  ["faiss_lock", "wal", "summary_shape", "cache_breaks"], "foggy", "other")
q("you know, the security one", "token",
  ["token", "shell_brace", "redact", "approval"], "foggy", "other")
q("the thing that was broken", "bash_exit",
  ["bash_exit", "drift", "workspace"], "foggy", "other")
q("fix the weird edit problem", "drift", ["drift", "crlf"], "foggy", "other")

# -- temporal / ordinal ----------------------------------------------------
q("the first bug we ever fixed", "bash_exit", ["bash_exit"], "temporal", "other")
q("the most recent fix", "token", ["token"], "temporal", "other")
q("what we worked on right before the WAL change", "wal", ["wal", "summary_shape"],
  "temporal", "other")

# -- negation --------------------------------------------------------------
q("the security fix that wasn't about the token", "shell_brace",
  ["shell_brace", "redact", "approval"], "negation", "other")
q("not the reranker floor thing, the OTHER memory fix", "faiss_lock",
  ["faiss_lock", "wal", "summary_shape"], "negation", "other")

# -- multi-hop / relational ------------------------------------------------
q("the bug that caused the ghost vectors in the index", "faiss_lock",
  ["faiss_lock"], "multi_hop", "other")
q("the fix the database-lock problem depended on", "wal", ["wal"], "multi_hop", "other")

# -- specific detail (summary may drop it; raw_content may keep it) --------
q("what was the exact request limit that got exceeded", "steps",
  ["steps", "triage_depth"], "specific_detail", "other")
q("the exact batch-window off-by-one in the editor", "drift", ["drift"],
  "specific_detail", "other")

# -- hard paraphrase (near-zero lexical overlap) ---------------------------
q("carriage returns rewritten across an entire source file", "crlf", ["crlf"],
  "paraphrase_hard", "other")
q("a wrapper that let a destructive command slip past the safety policy",
  "shell_brace", ["shell_brace"], "paraphrase_hard", "other")
q("stored recollections that described questions instead of outcomes",
  "summary_shape", ["summary_shape"], "paraphrase_hard", "other")


# --------------------------------------------------------------------------- #
# Build corpus and the per-target facts
# --------------------------------------------------------------------------- #

def build():
    rows, k2i = base.build_corpus(80)
    db = os.path.join(tempfile.mkdtemp(prefix="aeve_hard_"), "m.db")
    store = base.seed_store(rows, db)
    byid = {r["id"]: r for r in rows}
    # per conversation, targets oldest-first (for temporal / window logic)
    conv_targets: dict = {}
    for key, cid in k2i.items():
        r = byid[cid]
        conv_targets.setdefault(r["conversation_id"], []).append((r["created_at"], key, cid))
    for c in conv_targets:
        conv_targets[c].sort()
    return store, k2i, byid, conv_targets


def pick_other_conv(target_conv: str, conv_targets: dict) -> str:
    for c in sorted(conv_targets):
        if c != target_conv:
            return c
    return target_conv


# --------------------------------------------------------------------------- #
# Reachability of each paradigm (before ranking)
# --------------------------------------------------------------------------- #

def reach(store, k2i, byid, conv_targets, text, target, mode):
    tid = k2i[target]
    tconv = byid[tid]["conversation_id"]
    same = [k for _, k, _ in conv_targets[tconv]]        # oldest-first keys
    pos_from_end = same[::-1].index(target)              # 0 = newest in its conv

    if mode == "same":
        current = tconv
    elif mode == "oldsame":
        current = tconv                                  # asked from its own convo
    else:  # "other"
        current = pick_other_conv(tconv, conv_targets)

    # Aeve working memory: last W_WORKING of the CURRENT conversation
    working = (current == tconv) and (pos_from_end < W_WORKING)

    # Aeve long-term: excludes the current conversation
    ltr_reachable = (current != tconv)
    fts_ids = [cid for cid, _ in store.search_fts(
        text, top_k=10, project_id=PROJECT, exclude_conversation_id=current)]
    ltr_found = ltr_reachable and (tid in fts_ids)

    aeve = working or ltr_found

    # Full-chat: current conversation only
    fc_inf = (current == tconv)                          # "send everything"
    fc_fin = (current == tconv) and (pos_from_end < FULLCHAT_FINITE)

    return {
        "current": current, "tconv": tconv, "pos_from_end": pos_from_end,
        "working": working, "ltr_reachable": ltr_reachable, "ltr_found": ltr_found,
        "aeve": aeve, "fc_inf": fc_inf, "fc_fin": fc_fin,
    }


def main():
    store, k2i, byid, conv_targets = build()
    print(f"corpus: {len(byid)} memories across {len(conv_targets)} conversations, "
          f"{len(k2i)} targets")
    print(f"queries: {len(Q)}  |  working-memory window = {W_WORKING} targets, "
          f"full-chat finite window = {FULLCHAT_FINITE} targets\n")

    cats: dict = {}
    aeve_wins, aeve_loses = [], []
    fts_hit_when_reachable = [0, 0]      # [hits, reachable-and-should-rank]

    print(f"{'category':<18} {'query':<52} {'Aeve':>5} {'full∞':>6} {'note'}")
    print("-" * 104)
    for text, target, acceptable, cat, mode in Q:
        r = reach(store, k2i, byid, conv_targets, text, target, mode)
        cats.setdefault(cat, []).append(r)

        # ranking floor: when Aeve COULD reach it via long-term, did FTS surface it?
        if r["ltr_reachable"]:
            fts_hit_when_reachable[1] += 1
            if r["ltr_found"]:
                fts_hit_when_reachable[0] += 1

        note = ""
        if r["fc_inf"] and not r["aeve"]:
            note = "<< Aeve LOSES (same-convo old: elided + excluded)"
            aeve_loses.append((cat, text, r))
        elif r["aeve"] and not r["fc_inf"]:
            note = ">> Aeve WINS (cross-conversation; full-chat blind)"
            aeve_wins.append((cat, text, r))
        print(f"{cat:<18} {text[:50]:<52} {('yes' if r['aeve'] else 'NO'):>5} "
              f"{('yes' if r['fc_inf'] else 'no'):>6} {note}")

    print("\n" + "=" * 104)
    print("PARADIGM DIVERGENCE LEDGER")
    print("=" * 104)
    print(f"\nAeve reaches, full-chat CANNOT ({len(aeve_wins)}) — cross-conversation / "
          f"cross-session recall:")
    for cat, text, r in aeve_wins:
        print(f"  [{cat}] {text!r}  (target in {r['tconv']}, asked from {r['current']})")
    print(f"\nFull-chat reaches, Aeve CANNOT ({len(aeve_loses)}) — the split-memory gap:")
    for cat, text, r in aeve_loses:
        print(f"  [{cat}] {text!r}  (target is #{r['pos_from_end']+1}-newest in its own "
              f"conversation {r['tconv']}; working window={W_WORKING})")

    print("\n" + "-" * 104)
    print("RANKING FLOOR (FTS5 only; dense/selector need the models):")
    hits, tot = fts_hit_when_reachable
    print(f"  of {tot} queries Aeve could reach via long-term, FTS surfaced the "
          f"target in top-10: {hits}/{tot} = {hits/tot:.0%}")
    print("  (the miss is the selector's job — but only for what ranking surfaces)")

    print("\nBy category — FTS recall@10 among long-term-reachable queries:")
    for cat, rs in cats.items():
        reach_rs = [x for x in rs if x["ltr_reachable"]]
        if not reach_rs:
            print(f"  {cat:<18} n/a (all same-conversation)")
            continue
        hit = sum(1 for x in reach_rs if x["ltr_found"])
        print(f"  {cat:<18} {hit}/{len(reach_rs)} = {hit/len(reach_rs):>4.0%}")

    # --- queries NEITHER paradigm reaches ---
    both_fail = [(cat, text) for (text, target, acc, cat, mode), r in
                 zip(Q, [reach(store, k2i, byid, conv_targets, t, tg, md)
                         for (t, tg, ac, c, md) in Q])
                 if not r["aeve"] and not r["fc_inf"]]
    print(f"\nNEITHER paradigm reached ({len(both_fail)}) — the genuinely hard core:")
    for cat, text in both_fail:
        print(f"  [{cat}] {text!r}")
    print("  (temporal/ordinal + negation: no lexical hook for retrieval, and "
          "cross-conversation so\n   full-chat is blind. Aeve HAS the timestamps "
          "to answer 'first'/'latest' — it just doesn't route on them.)")

    # --- the same-conversation gap, swept over the working-memory window ---
    print("\n" + "-" * 104)
    print("SAME-CONVERSATION GAP — Aeve's structural weakness, swept over the "
          "working window W:")
    print("  (a target is UNREACHABLE while inside its own conversation once it "
          "falls outside the last W\n   tasks: elided from working memory AND "
          "excluded from long-term. Full-chat keeps it until overflow.)\n")
    total_targets = sum(len(v) for v in conv_targets.values())
    for W in (1, 2, 3, 4):
        gap = sum(max(0, len(v) - W) for v in conv_targets.values())
        print(f"    W={W}: {gap}/{total_targets} of a conversation's own tasks "
              f"unreachable from within it")
    print("\n  In a REAL long chat this is the whole early history of the session, "
          "invisible until you\n  start a NEW conversation (where long-term stops "
          "excluding it). The fix: exclude only the\n  turns still verbatim in "
          "working memory, not the entire current conversation.")

    print("\n" + "=" * 104)
    print("HONEST NOTE ON THE 16:2 SPLIT")
    print("=" * 104)
    print("The 16 'Aeve WINS' are cross-conversation by construction (I asked them "
          "from another chat) —\nthey show the CAPABILITY gap, not a natural hit "
          "rate: full-chat CANNOT do cross-session recall\nat all, at any accuracy. "
          "The 2 'Aeve LOSES' are the reverse capability gap, and they are the\n"
          "actionable bug. Within a SINGLE conversation the two paradigms tie on "
          "recent turns (Aeve's\nworking memory == full-chat's recent window) and "
          "diverge only at the old-turn boundary above.")


if __name__ == "__main__":
    main()
