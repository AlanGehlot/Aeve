# Design draft — the sense space and the linkage map

*A third ranking axis: compare MEANING, symmetrically, in a space both the
report and the code are projected into.*

Status: **draft, unbuilt.** Nothing here is measured. The last section is the
experiment that decides whether it lives.

---

## Why

Phase 2 today compares two things: the shape of the data flow (`symbolic` /
`align`) and the name (`name_sim`). Both are narrow in the same way:

* **Structure is blind to purpose.** `validate_timestamp` and `clamp_volume`
  can have identical flow — a call, a comparison, a branch, a return. The
  structural layer cannot separate them, and on a 900-candidate pool there are
  dozens of functions with the same shape.
* **Names are brittle.** The report says "verify", the code says `check_valid`.
  `name_sim` is a character-ratio, so it sees almost nothing.
* **And WordNet only flows one way.** `land_english` already bridges the
  report's English toward the repo's identifiers — that is what `bridge()` is —
  but the code never expands back toward English. The query is normalised; the
  candidate is not. So the comparison happens in the repo's vocabulary, and
  whatever the report said in different words is lost before the comparison.

The proposal: build **one space** that both sides are projected into, so
"verify" and `check_valid` meet at the same coordinate, and compare there.

---

## The space

Three kinds of axis, all of them discrete and inspectable.

| axis | source | example |
|---|---|---|
| **S** — sense | WordNet synset ids (nouns and verbs) | `verify.v.01`, `timestamp.n.01` |
| **C** — construct | canonical `.scm` capture names | `control.repeat`, `control.exception`, `control.conditional` |
| **R** — repo-native | identifier pieces with no WordNet entry | `csrf`, `sqlmigrate`, `wcs` |

The **C axes are what make this polyglot.** Python's `for`/`while`, Rust's
`loop`, Go's `for` all reach `control.repeat` through `highlights.scm`, with
nothing hardcoded — the same property `c2e_scm` already gives the token
classes. The **R axes exist because WordNet does not know what a codebase talks
about**, and dropping those pieces would throw away the most discriminative
words in the repo.

A projection is a **sparse weighted bag** over these axes. Not a dense vector:
every coordinate has a name you can print, which is what lets you answer "why
did these two match" — and that is a product property, not just a debugging
convenience.

---

## Projecting the code

Per function, built once at dictionary time.

**1. Its own identifiers.** Every identifier in the function's lines →
`segment()` → pieces → sense resolution → S axes. Pieces with no synset become
R axes.

**2. Its own constructs.** The `.scm` capture of each token in its lines →
C axes. `try`/`except` in the body puts `control.exception` in the bag.

**3. Its docstring, if it has one.** First line only. It is the one place a
function states its purpose in English, and it is free. Absent in most code, so
it can never be relied on — a contributor, not a foundation.

**4. THE LINKAGE MAP — one hop out, at decayed weight.**

This is the part that is genuinely missing today. `symbolic` sees
`CALL(f0, v0)`: a call happened, identity discarded. But *what a function calls
is what it is for*. A function that calls `parse_timestamp`, `normalise_tz` and
`raise ValueError` is about timestamps, whatever it happens to be named.

So: resolve each callee name through `contains` / `container` (already built by
`declared_in`) and the postings, project the callee's own identifiers, and add
them at **0.5**. The callee's callees are not followed — two hops and every
function in the repo reaches every other one.

**5. File and class sense — inward linkage, at 0.25.** The enclosing class name
and its sibling method names, and the module path words. A method of
`SessionStore` inherits some of what `SessionStore` means. This is the
"interconnecting file sense": a function is partly defined by its neighbours.

Decay matters. Own identifiers at 1.0, callees at 0.5, container at 0.25 — so a
function is mostly itself, and context only breaks ties.

---

## Projecting the report

**1. The report's words** → `english_words` → sense resolution → S axes.

**2. The model's expansion terms** (`--terms`) → the same treatment.

**3. The model's FLOW, mapped to the same C axes.** `LOOP_BODY` →
`control.repeat`. `EXCEPT` → `control.exception`. `BRANCH_TRUE` →
`control.conditional`.

That third one is the quiet unification. The structural guess and the code's
real constructs currently live in two different vocabularies compared by
`align`; here they land on **the same axes** as the words. A report that says
"hangs forever" and a guess that says `LOOP_BODY` and a function that contains
`while` all meet at `control.repeat`, by three different routes.

---

## Weighting, or: how this fails

**Rarity, always.** An axis half the repo shares is the keyword floor all over
again — every function has `if`, every function returns. Weight each axis by
its idf across functions, and **drop any axis present in more than 20% of
them**, exactly as `pscope` already does for path words. Without this the layer
will appear to work while ranking nothing, because everything will match
everything.

**Cap hypernym climbing at one hop, and consider zero.** WordNet's hierarchy is
seductive and it collapses: two levels up from anything is `entity`. If a hop
is used at all it must be at heavy decay and only for the query side.

**Disambiguate senses using the corpus, not WordNet's ordering.** `set` has
dozens of senses; this repo uses one. Pick the sense whose other lemmas
actually appear in this repo's vocabulary, and cache the choice per (word,
corpus). Deterministic, repo-grounded, and no model in the loop — which is the
property that distinguishes this from "just use an embedding".

**Sublinear term frequency.** A function mentioning `path` forty times is not
forty times more about paths.

---

## Where it plugs in

**Phase 2 — one new scalar.** `sense_sim`: the idf-weighted cosine between the
report's bag and the candidate's bag. It joins `lexical`, `name_sim`,
`n_paths_ratio` in `align.SCALAR_NAMES`, and the tuner weighs it like anything
else. Everything downstream is unchanged — this is deliberately the smallest
possible incision.

**Phase 1 — optionally, and measured separately.** The same space can widen
what *lands*: take the report's high-idf axes and admit the repo identifiers
that share them. That could raise **presence**, not just rank, and the 24
currently-unreachable cases are where to look for evidence. Keep it behind its
own flag so the two effects never get confused with each other.

**Cost.** Build: one extra pass over identifiers, with memoised WordNet lookups
— the expensive part is already paid by reading the corpus. Storage: ~30–80
non-zero axes per function. Runtime: one sparse dot product per candidate,
which is nothing next to the AST walk already being done.

---

## What would make this worth keeping

It has to beat three cheaper things, and the honest comparison is against all
of them:

1. **Doing nothing.** Today's `lexical + name_sim + structure`.
2. **A dense embedding.** `c2e_embed.py` and the int8 ONNX embedder already
   exist. An embedding composes better and covers code jargon better. What it
   does not give you is determinism, offline operation, and an explanation —
   which are real product properties, but they have to be *paid for* with
   comparable accuracy, not asserted.
3. **The linkage map alone, without WordNet.** Callee identifiers as plain
   tokens, no sense resolution. If this scores the same, the whole WordNet
   layer is decoration and the linkage was the real idea.

That third comparison is the one to run first, because it is nearly free and it
isolates which half of the proposal is doing the work.

---

## The experiment that decides it

Same discipline as everything else here: it does not get to be believed because
it is elegant.

**Ablation ladder**, all on the same cache, TEST only:

| configuration | what it isolates |
|---|---|
| structure + lexical + name | today |
| + linkage map, tokens only | is one-hop context the whole story |
| + sense space, no linkage | is WordNet normalisation the whole story |
| + both | do they compose |
| dense embedding scalar instead | is any of this beating the boring option |

**Kill criteria, decided in advance:**

* the tuner drives its weight to ~0 on TEST → it carries no information the
  other layers did not already have
* Hit@10 moves less than fold noise (±5 points on 38 validation cases) →
  indistinguishable from nothing
* it helps only on cases where the report already named the function → it is
  `name_sim` with extra steps

**And the check that matters most:** does it move cases that are *present but
buried*? Those are the ones the ranker currently fails on. A layer that only
reorders cases already in the top 10 has changed nothing worth having.

---

## Honest risks

* **The collapse illusion.** Aggressive normalisation makes everything match
  everything, which reads as "it's working" right up until Hit@10 fails to
  move. The >20% axis guard is the defence, and it should be checked by
  printing the axis distribution, not assumed.
* **WordNet's coverage of code is poor.** The R axes patch it, but the words
  that survive sense resolution will skew generic — `get`, `set`, `value` —
  and those are exactly the ones with no discriminative power. Watch what
  fraction of a function's bag is S versus R.
* **The linkage map needs the call graph to be right.** `contains` /
  `container` come from `declared_in`, which is binding-level, not
  resolution-level: two classes with a `save` method are indistinguishable.
  Ambiguous callees should contribute at reduced weight or not at all.
* **It is one more thing to keep polyglot.** The C axes come from `.scm` and
  are fine. WordNet is English-only, which is acceptable — identifiers are
  overwhelmingly English even in non-English codebases — but it is an
  assumption worth stating rather than discovering.
