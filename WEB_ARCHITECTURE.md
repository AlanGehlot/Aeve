# The token web — architecture, and an honest attempt to kill it

A design for locating a bug from a plain-English symptom, replacing the
retrieval pipeline that measured **0% recall@1** once its answer leak was
removed.

Nothing here is built. This document exists to find the fatal flaw before the
week is spent, because the previous design's fatal flaw was found after it.

---

## 1. The idea

One heterogeneous graph over three kinds of node:

| node kind | edges from | example |
|---|---|---|
| **English** | WordNet: synonym, hypernym, antonym | `negative` ↔ `minus` ↔ `below zero` |
| **Code** | co-occurrence observed in the corpus, PMI-weighted | `timedelta` ~ `total seconds` ~ `utcnow` |
| **Seam** | identity — the same node | `minus` is *both* an English word and what the renderer emits for `-` |

The seam is the mechanism. WordNet alone can never reach code; corpus
co-occurrence alone can never reach a user's words; the union crosses, through
the words that live in both.

**Query path.** The LLM turns the user's complaint into intent terms. Those are
walked through the graph, landing on code tokens. The landed tokens are
composed into a line. That line is matched against the corpus **at line
granularity**, and a hit is confirmed by whether the *next few lines* also
score — if the neighbourhood does not sustain, abandon it and move on.

Critically: **the LLM never writes code.** It supplies English intent; the graph
supplies every code token. A generated line can only contain vocabulary this
repo actually uses, connected the way this repo actually connects it. That is
the property HyDE lacks — HyDE will happily invent `self.device.snapshot()` for
a repo that says `async_camera_image`.

```
"next departure time is always wrong by several hours,
 sometimes shows negative remaining time"
        |
        v  LLM: intent terms
  departure, time, remaining, negative, offset
        |
        v  WordNet hop
  scheduled, arrival, left, until, minus, subtract
        |
        v  SEAM: which of those are corpus tokens?
  scheduled, until, minus
        |
        v  corpus co-occurrence hop
  timedelta, total, seconds, utcnow, max, zero, next
        |
        v  compose
  "return scheduled minus utcnow total seconds"
        |
        v  match LINES, confirm with the next 1-4
  a run of consecutive lines in netatmo/coordinator.py
```

---

## 2. Storage

Not a nested dictionary. From `time`, WordNet yields ~20 lemmas; each that is a
code token co-occurs with hundreds of others. Two hops is ~10,000 nodes **from
one word**, and a query has six. Nesting also fixes one direction, and the
design needs both.

One weighted edge table:

```sql
edges(src TEXT, dst TEXT, kind TEXT, w REAL)
  index on (src)   -- forward
  index on (dst)   -- backward
```

`kind ∈ {syn, hyper, cooc, seam}`, each with its own weight scale. One-to-many
is just many rows with different `w`. Traversal is `SELECT dst, w FROM edges
WHERE src=? ORDER BY w DESC LIMIT k` — and that `LIMIT k`, per hop, is the only
thing standing between this and returning the whole corpus.

**Two vocabulary rules, complementary:**

- **Do not expand** a word the repo already speaks. It needs no bridge, and
  expanding it is how "it's showing on" became a query for the identifier
  `is_on`, which beat the real bug 25.1 to 13.6.
- **Do keep** only expansions the repo *does* speak. `nation` is not an
  identifier in ha_core; `condition` is. Most wrong WordNet senses die for free,
  with no disambiguation model.

Between them the English half collapses from WordNet's 150,000 nodes to the few
thousand that can actually reach code.

---

## 3. Line granularity, and why it is the strongest piece

`rank_vector` **already computes** per-window scores and then destroys the
structure:

```python
for (idx, off), sc in zip(owner, sims):
    if sc > best.get(idx, -2.0):
        best[idx] = float(sc)      # max over windows, collapse to the function
```

Every window's score, and how many of them scored, is available and thrown
away. Two reasons that matters:

**Dilution.** `insteon/services.py::async_setup_services` ranked 580. It is a
long registration function; the buggy line's signal is averaged against
everything around it. A whole function is the wrong document size when the
defect is one line.

**Contiguity is a much sharper test than similarity.** In ~1M lines, one line
matching a query is meaningless — thousands will. Four *consecutive* lines
scoring is rare in a way that is hard to hit by accident. Early abandon makes it
cheap: extend while it scores, drop the region the moment it does not.

And it is what makes composition coherent. Generating a line-shaped hypothesis
and matching it against whole-function documents is a granularity mismatch.
Generate a line, match lines, confirm with neighbours — the pieces finally
agree.

**Do it after the gate.** A million line-units is 8× the index and far too much
to embed. The gate narrows to a few hundred functions ≈ a few thousand lines.
Coarse gate on functions, fine ranking on lines. That ordering is what makes it
affordable at all.

---

## 4. The flaws

Ranked by how likely each is to be fatal.

### 4.1 The query is the only source of information — and you named this

Every step after the LLM is a deterministic transformation. The graph does not
*add* knowledge; it *amplifies* whatever the expansion produced, including the
errors, with equal enthusiasm. The ceiling of the whole system is the quality of
one LLM call.

Worse, there is a squeeze: if the model is good enough to produce the right
expansion, it is probably good enough to find the bug directly given the file
list. The graph's value therefore lives in a narrow band — the model must know
the *concept* but not this repo's *vocabulary*. That band is real (no model
knows `_attr_is_on` a priori) but it is narrower than it first looks.

**§5 is the proposed fix, and it is the most important section here.**

### 4.2 Line granularity may destroy recall while improving precision

A function has ~200 tokens; a line has ~8. Fewer tokens means less chance of any
overlap with the query. Contiguity is supposed to rescue this — but contiguity
can only *extend* a seed, and if no single line matches there is no seed to
extend.

So line granularity and a low-vocabulary-overlap query pull against each other,
and this design has both. Mitigation: seed at function level (where overlap is
likelier), then rank lines *within* the seeded function. Coarse to fine, twice.

### 4.3 The seam may be tiny, and nobody has measured it

The entire design rests on words that are both English and code tokens. Split
`async_forward_entry_setups` and you get `async, forward, entry, setups` —
`forward` and `entry` are in WordNet, `async` is not. Now go the direction that
matters, from a user's words: `remaining` probably appears somewhere in ha_core;
`departure` may appear nowhere at all.

**If the seam is small, no traversal crosses and everything downstream is
decoration.** This is the cheapest thing to measure and it should be measured
first — §6.1.

### 4.4 WordNet supplies the wrong kind of link for the hardest part

WordNet encodes *lexical* relations. `remaining` → `left` works. But "wrong
direction" → sign flip is a **causal** relation, not a lexical one, and no
amount of synonym walking produces it. The single most valuable edge in the
whole design — effect word to operator — is exactly the edge WordNet does not
have.

So that edge has to come from somewhere else: the LLM, or a hand-authored table.
A hand-authored table is `make_plans.py` again — per-framework, does not
generalise, and this project has already been burned by one.

### 4.5 The graph generates correct code; the bug is the incorrect line

High-PMI paths are what the repo does *right*. Composing along them produces the
canonical version, not the flipped sign. For finding the *region* that is fine.
For finding the defect it is backwards — which points at the inverse use of the
same graph (§7).

### 4.6 Composition may be inert

Lexical and structural scoring are order-independent: a composed line scores
identically to its unordered bag of tokens. Only the embedder is sensitive to
word order, and only weakly. So the composition step is real work whose payoff
depends entirely on one ranker — and the honest question is whether it beats
simply embedding the expanded terms.

---

## 5. Making the query align — the controlled vocabulary

This is the answer to "we have to do something so it aligns with our system."

The failure mode of free-form expansion is that the LLM emits vocabulary the
corpus does not contain, and then no traversal starts. But **the renderer
already defines a closed vocabulary**, and it is small:

```
24 operator tokens, total:
  and, contained-in, equals, false, floor-divided-by, greater-or-equal,
  greater-than, is-identical, is-none, is-not-identical, is-not-none,
  less-or-equal, less-than, minus, modulo, none, not, not-contained-in,
  not-equals, or, plus, times, true, true-divided-by
```

So do not ask the model to "expand into programming terms" — an unbounded
request with an unbounded failure surface. Ask it to **classify into the
corpus's own controlled vocabulary**:

| slot | space | example |
|---|---|---|
| operators implicated | those 24 | `minus`, `less-than` |
| effect shape | ~7 | value goes negative / stuck boolean / off-by-one |
| where | the directory listing | `components/netatmo/` |
| nouns | corpus identifier vocabulary | `interval`, `scheduled` |

Every slot is a choice from an enumerable set drawn from the corpus itself.
That makes the output **checkable** — an answer outside the set is rejected,
not silently absorbed — and it removes the "model invents vocabulary that
doesn't exist" failure entirely.

It also revives dead machinery. `StructuralIndex` weights operators at 2.0,
double idents. No symptom has ever contained an operator word, so that weight
has been scoring against an empty set since the day it was written. A controlled
expansion is the first thing that would ever populate it.

And it narrows §4.1's squeeze into something defensible: the model is not being
asked to find the bug, only to pick from a menu. That is a much smaller ask
than "write the function", and much more reliable.

---

## 6. Three experiments that kill this cheaply

None needs the pipeline. Each is an afternoon. Run them in order and stop at the
first failure.

### 6.1 Does the seam exist?

Take the corpus identifier vocabulary. Take WordNet. Intersect. **How many
words are in both, and — walking from the twenty symptoms' words — how many
reach a corpus token in ≤2 hops?**

If a user's words cannot reach code, nothing else matters. This is hours of
work and it gates everything.

### 6.2 Do landed tokens hit the target above chance?

For each of the 20 symptoms: expand, traverse, collect landed tokens. What
fraction appear in the **true** function's rendered text, versus a random
function's?

No retrieval, no ranking, no leak surface — the symptom goes in, tokens come
out, and the target is used only to score afterwards.

### 6.3 Does contiguity separate the true region?

For each planted bug, score the true line's 4-line neighbourhood against random
4-line neighbourhoods **in the same file**. Same file matters: it controls for
the component, which is the one thing the gate already gets right.

If the true neighbourhood does not sustain a higher run than its own file's
average, contiguity is not a signal here.

---

## 7. The inverse, which may be the better use of the same graph

Everything above uses the graph to find lines *similar to a generated
hypothesis*. The same structure supports the opposite question:

**Which lines are improbable given the corpus itself?**

If 400 places compute `remaining` as `max(0, (departure - now).total_seconds())`
and one computes `(now - departure)`, that line is a low-probability path
through the web. **The codebase votes against it with no query involved.**

That property is worth stating plainly: it does not depend on the symptom's
vocabulary at all — which is precisely where every measurement in this project
collapsed. The symptom would only have to narrow *where* to look, and narrowing
to a component is the one thing the existing gate does reliably.

It shares the same build (the co-occurrence graph), so 6.1 and 6.2 are not
wasted if the answer turns out to be this one instead.

---

## 8. Verdict

The design is buildable and the pieces are mostly cheap. Its survival depends
on §4.3 (does the seam exist) and §4.4 (where does the effect→operator edge come
from), and §5 is the only reason to think the query side can be made reliable.

Two things this project has already learned the hard way, which apply directly:

- **Measure each piece alone before wiring it in.** The graph gate was
  built, sounded right, and cost a rank-3 case; the reservation ordering was
  built, tested, and contributed nothing on top of the path weight. Both were
  caught only because they had their own ablation column.
- **A hand-written table that covers exactly the eval's cases proves nothing.**
  `llm_expand.py` matched 20 of 20 on the tuned set and 0 of 20 on held-out
  wording. Any effect→operator table written for these seven bug kinds will do
  the same thing unless it is tested on kinds it was not written for.
