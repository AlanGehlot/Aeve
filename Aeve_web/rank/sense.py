"""sense -- one space the report and the code are BOTH projected into.

WHAT THIS ADDS THAT THE OTHER LAYERS CANNOT

`align` compares the SHAPE of the data flow, and shape is blind to purpose:
`validate_timestamp` and `clamp_volume` can have identical flow -- a call, a
comparison, a branch, a return -- and on a 900-candidate pool dozens of
functions share that shape. `name_sim` is a character ratio, so "verify" and
`check_valid` look like strangers to it.

And WordNet, today, only flows ONE WAY. `land_english` bridges the report's
English toward the repo's identifiers; the code never expands back toward
English. The query is normalised, the candidate is not, so the comparison
happens in the repo's vocabulary and whatever the report said in different
words is already lost.

THE SPACE

Three kinds of axis, all discrete and printable -- a sparse, inspectable
embedding rather than a dense one:

    s:<synset>   a WordNet sense                       s:repeat.v.01
    r:<piece>    a word WordNet does not know          r:sqlmigrate
    r:<stem>~    a shared prefix, standing in for morphology    r:excep~

THERE IS NO SEPARATE AXIS FAMILY FOR CONSTRUCTS, AND THAT IS THE WHOLE POINT.

The first build had one -- `c:keyword.repeat` -- with a hand-written table
saying which English words reached it. That table WAS the design failing: it
had to be rewritten for every language and every new word, and `repeat` the
word and `c:keyword.repeat` the axis were different coordinates that only met
because somebody typed them next to each other.

A capture name is English. `keyword.control.repeat` splits to
['keyword','control','repeat']; `keyword` and `control` are dropped because
they appear in most capture names and so describe the SET rather than the
member; `repeat` goes through `Senses.of` like any other word and lands on
`s:repeat.v.01`. A report saying "loop" lands on `s:iteration.n.01` and
`s:repeat.v.01` too, because WordNet has that edge. So:

    the code     `try`   -> keyword.exception -> except... -> r:excep~
    the guess    EXCEPT  -> except                          -> r:excep~
    the report   "exception"                                -> r:excep~

three routes, one coordinate, and nothing written down that names a language.
Rust's `loop`, Go's `for` and Python's `while` all carry a capture whose name
contains `repeat` or `loop`, so they arrive without a line of code here
changing.

MEASURED CAVEAT, and it is a real one: with MAX_RELATED at its measured
default of 0, the routes close through the STEM and LITERAL axes as shown
above, not through the synset graph. `loop`~`repeat` -- the purely semantic
bridge, the thing WordNet was brought in for -- is currently switched off
because turning it on made the median rank worse on every setting tried. See
MAX_RELATED. The sense axes still do real work (they are 3,039 of 5,694 and
`board`, `dice`, `parse`, `node` all resolve correctly); it is the second hop
that does not pay.

WHAT THIS COSTS, MEASURED AND STATED: the old table also asserted
crash->exception and error->exception, and WordNet has NO path between those.
Those pairs no longer link through the construct axes. They can still meet on
the code's own identifiers -- a function that raises has `raise` and `error` in
its bag -- but the free lunch is gone. Polyglot was the trade.

The R axes exist because WordNet does not know what a codebase talks about.
`sqlmigrate` matching `sqlmigrate` is perfect evidence and needs no sense at
all, and dropping unresolvable pieces would throw away the most discriminative
words in the repo. The stem axes exist because WordNet has no edge from
`except` to `exception`: derivational links cover `iterate`/`iteration` but not
morphology in general, and a shared prefix is the cheapest stand-in that does
not assume English suffix rules.

THE LINKAGE MAP

`symbolic` sees `CALL(f0, v0)`: a call happened, identity discarded. But what a
function CALLS is what it is for. A function calling `parse_timestamp`,
`normalise_tz` and raising `ValueError` is about timestamps whatever it is
named. So a function's bag is:

    its own identifiers and constructs            1.0
    the identifiers of what it CALLS (one hop)    0.5
    its class, its siblings, its module path      0.25

One hop only. Two, and every function in the repo reaches every other one.

WORDNET PROPOSES, THE CORPUS DISPOSES

Every expansion is a hypothesis that this repo has to confirm:

  * a sense is chosen by how many of that synset's OTHER lemmas this repo
    speaks -- not by WordNet's ordering, which is frequency in a general
    corpus and says nothing about your code. `set` resolves differently in a
    repo that also says `assign`, `store` than in one that says `union`,
    `member`.
  * an unresolvable word stays an R axis rather than being guessed at.
  * when two senses tie, BOTH go in at half weight. A confident wrong sense is
    worse than an honest split.
  * any axis more than `max_share` of the corpus carries is DROPPED, exactly
    as `pscope` drops path words owning >20% of the files. An axis every
    function has is the keyword floor again: it cannot rank anything, and it
    is the specific way this idea fails while looking like it works.

WITHOUT NLTK THIS STILL RUNS, and degrades into precisely the cheap ablation
row worth measuring anyway: morphology + linkage + constructs, no senses. It
says so loudly rather than silently scoring zeros, because a dead seam that
nobody notices has happened here before.
"""
from __future__ import annotations

import math
import os
import re
import sys
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
#: REVERSED ON PURPOSE. `insert(0, ...)` in forward order leaves the
#: GRANDPARENT directory first, which is how a stale `c2e_scm.py` two levels up
#: silently shadowed the real one and turned the construct axes off with only a
#: swallowed "no highlights.scm" to show for it. Nearest wins.
for _p in (os.path.dirname(os.path.dirname(HERE)), os.path.dirname(HERE), HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

#: How much of the corpus an axis may cover before it is noise. Same number and
#: same reasoning as `pscope`'s path-word guard in c2e_web.
MAX_SHARE = 0.20
#: Linkage decay. A function is mostly itself; context only breaks ties.
W_SELF, W_CALL, W_CONTEXT = 1.0, 0.5, 0.25
#: Pieces shorter than this are noise (`id`, `x`, `fn`).
MIN_PIECE = 3
#: How many callees to follow per function. A dispatch table with 200 calls
#: would otherwise drown its own identity in its callees'.
MAX_CALLEES = 24
#: Prefix length for the morphological stem axis. 5 keeps `except`/`exception`
#: and `iterate`/`iteration` together without merging `cond`/`config`.
STEM_LEN = 5
#: How hard the non-literal claims are priced. See `Senses.of`.
W_STEM, W_RELATED, W_HYPER = 0.5, 0.4, 0.25
#: A construct name may not spray more than this many axes.
MAX_NAME_AXES = 8
#: Neither may one word's WordNet neighbourhood -- AND MEASUREMENT SET THIS TO
#: ZERO, which is the most uncomfortable number in this file.
#:
#: The hop (derivational forms, similar-to, one hypernym) is what lets `loop`
#: and `repeat` meet through the synset graph, and it is the strongest argument
#: for using WordNet at all rather than plain string matching. On L2D, 20
#: cases, sense alone:
#:
#:     expansion 0   median 36   top10 6/20  top20 8/20   3,759 axes
#:     expansion 1   median 40   top10 5/20  top20 8/20   4,393 axes
#:     expansion 2   median 42   top10 6/20  top20 8/20   4,850 axes
#:     expansion 6   median 43   top10 6/20  top20 8/20   5,694 axes
#:
#: Monotone the wrong way, and top-10/top-20 never move at all. That is the
#: collapse illusion this file keeps warning about, caught rather than shipped:
#: every hop adds axes that make everything a little more like everything.
#: The mechanism stays because 20 cases cannot decide it -- it is one flag to
#: re-test on the 240-case set -- but it defaults OFF, because the measurement
#: we HAVE says off.
#:
#: With it off, the seam still closes: `keyword.exception` and `EXCEPT` meet on
#: the stem axis `r:excep~`, `keyword.return` and `RETURN` on `r:return`. What
#: is lost is the purely-semantic bridge -- `loop`~`repeat` -- which is exactly
#: the part WordNet was supposed to be for. Worth knowing.
MAX_RELATED = 0
#: A sense within this fraction of the best is a tie, and ties are kept.
TIE_BAND = 0.80
#: The definition corroborates; the lemmas are the evidence.
W_GLOSS = 0.5
#: The subject field breaks ties, and only ties. It must never outweigh the
#: repo actually speaking a sense's words.
W_DOMAIN = 1.0
#: Domain shares are small fractions; this puts them on the same scale as a
#: single rare-word lemma hit without letting them dominate one.
_DOMAIN_SCALE = 8.0
#: A line may not carry more axes than this. One hop of linkage pulls a whole
#: callee bag onto a single line, and a `render()` call in a 900-line module
#: would otherwise make that line mean everything.
MAX_LINE_AXES = 64
#: How much of a function's score comes from its BEST LINE rather than from
#: the whole function averaged together. See `similarity`.
#:
#: THE ONLY THING IN THIS FILE THAT HAS MOVED TOP-10. Sense alone, L2D, 20
#: cases -- every other mechanism here was flat at 6/20 and 8/20 no matter what
#: it was set to:
#:
#:     mix 0.00  median 36  top10 6/20  top20 8/20   <- function bag only
#:     mix 0.25  median 34  top10 5/20  top20 9/20
#:     mix 0.50  median 38  top10 7/20  top20 9/20
#:     mix 0.75  median 42  top10 8/20  top20 9/20
#:     mix 1.00  median 40  top10 7/20  top20 9/20   <- best line only
#:
#: Top-10 is non-monotone, so 0.75 winning by two cases out of twenty is not a
#: result, it is a coin. 0.5 is the default because every mix at or above it
#: beats the function-only bag on both top-10 and top-20, which is the claim
#: the data supports; WHICH mix is a one-flag sweep on the 240-case set.
LINE_MIX = 0.5

_WORDS = re.compile(r"[a-z]+")
#: Function words a WordNet gloss shares with every other gloss. Not domain
#: knowledge -- these are English, and they would be the stop-list for any
#: corpus in any codebase.
_GLOSS_STOP = frozenset("""that which with this these those from into onto upon
    have has had been being does done such then than they them their there here
    what when where while would could should must also very more most some any
    each other another same used using use make makes made take takes given
    give gives""".split())


# --------------------------------------------------------------------------- #
class Senses:
    """word -> axes, resolved against ONE corpus and cached for it.

    THIS IS THE ONLY DOORWAY INTO THE SPACE. An identifier piece, a word from
    the bug report, a segment of a tree-sitter capture name and a segment of a
    guessed flow op are all just WORDS, and they all come through here. That is
    what makes `while` in the code and "loops forever" in the report land on the
    same coordinate WITHOUT a table saying so -- the capture is named
    `keyword.control.repeat`, "repeat" is a word, and WordNet already knows
    that "loop" and "repeat" are the same idea.

    FOUR KINDS OF AXIS COME OUT, and each is a different strength of claim:

      r:<word>        1.00   the literal word. Always emitted, never guessed.
      s:<synset>      1.00   a sense the CORPUS supports (split when tied)
      s:<related>     0.40   derivationally related / similar-to that sense
      s:<hypernym>    0.25   ONE hypernym hop, and one only -- two levels up
                             from anything is `entity` and the space collapses
      r:<stem>~       0.50   the first STEM_LEN characters. WordNet has no
                             edge from `except` to `exception` or `iterate` to
                             `iteration`, and no amount of hypernym climbing
                             invents one; a shared prefix is the cheapest
                             language-agnostic stand-in for morphology. The `~`
                             suffix keeps it from ever colliding with a real
                             word of that length.

    The decay is the point. A literal match is evidence; a hypernym two words
    happen to share is a hint, and it is priced like one.
    """

    def __init__(self, vocab_pieces, verbose=True):
        #: A SET or a Counter. Given a Counter, a supporting word is priced by
        #: how RARE it is in this repo -- matching `panel` in a repo that says
        #: `panel` nine thousand times is not evidence of anything.
        self.vocab = vocab_pieces
        tot = sum(vocab_pieces.values()) if isinstance(vocab_pieces, Counter) else 0
        self.w_of = ({w: math.log(1.0 + tot / max(1, n))
                      for w, n in vocab_pieces.items()} if tot else
                     {w: 1.0 for w in vocab_pieces})
        self.domain = {}
        self._memo = {}
        self.wn = None
        self.resolved = self.unresolved = 0
        try:
            from nltk.corpus import wordnet as wn
            wn.synsets("test")                      # force the corpus to load
            self.wn = wn
        except Exception as ex:                     # noqa: BLE001
            if verbose:
                print(f"  sense: WORDNET UNAVAILABLE ({type(ex).__name__}). "
                      f"The space still runs on constructs, linkage, stems and\n"
                      f"         literal pieces -- which is the "
                      f"'no-WordNet' ablation row, not the full idea.\n"
                      f"         Fix with: pip install nltk && python -c "
                      f"\"import nltk; nltk.download('wordnet')\"", flush=True)

    def learn_domains(self):
        """Which WordNet TOPIC DOMAINS does this corpus live in? Ask the corpus.

        WordNet tags some synsets with a subject field -- `iteration.n.01` is
        `computer_science.n.01`, `reprise.v.01` is `music.n.03`, `key.n.09` is
        `basketball.n.01`. That tag is exactly the missing evidence: the reason
        `loop` resolved to `closed_circuit.n.01` is that nothing told the
        scorer this is a codebase and not an electronics catalogue.

        NOTHING IS ASSERTED HERE. The preferred domains are counted from the
        repo's own vocabulary -- every domain-tagged sense of every word the
        repo uses, tallied -- so a codebase self-selects computer_science and
        mathematics, and a repo full of audio code would self-select music
        without a line changing. That is the same "the corpus disposes"
        principle as sense support itself, applied one level up.

        Coverage is thin (WordNet tags a minority of synsets) so this can only
        ever be a tie-breaker, which is what W_DOMAIN prices it as.
        """
        if self.wn is None:
            return self
        tally = Counter()
        for w in self.vocab:
            if len(w) < MIN_PIECE:
                continue
            try:
                syns = self.wn.synsets(w)[:8]
            except Exception:                                  # noqa: BLE001
                continue
            for sy in syns:
                for d in sy.topic_domains():
                    tally[d.name()] += 1
        tot = sum(tally.values())
        if tot:
            self.domain = {d: k / tot for d, k in tally.items()}
        return self

    def of(self, word):
        """-> [(axis, weight)]. Always non-empty: the literal piece survives."""
        hit = self._memo.get(word)
        if hit is not None:
            return hit
        out = [(f"r:{word}", 1.0)]
        if len(word) > STEM_LEN:
            out.append((f"r:{word[:STEM_LEN]}~", W_STEM))
        if self.wn is not None and len(word) >= MIN_PIECE:
            scored = []
            for syn in self.wn.synsets(word)[:12]:
                sup = self._support(word, syn)
                if sup > 0:
                    scored.append((sup, syn.name(), syn))
            if scored:
                scored.sort(key=lambda t: (-t[0], t[1]))
                top = scored[0][0]
                #: A TIE IS NOT A DECISION -- but the score is continuous now,
                #: so the tie band is RELATIVE. Anything within TIE_BAND of the
                #: best shares the weight; a confident wrong sense is worse than
                #: an honest split, and an exact-integer tie test would call
                #: 0.91 and 0.90 different when they are not.
                keep = [(n, sy) for s_, n, sy in scored
                        if s_ >= top * TIE_BAND][:3]
                share = 1.0 / len(keep)
                near = {}
                for n, sy in keep:
                    out.append((f"s:{n}", share))
                    #: THE BRIDGE. `iterate` -> repeat.v.01 is a synset away;
                    #: `loop` -> iteration.n.01 -> `iterate` is a derivation
                    #: away. Without this hop the two never meet and the point
                    #: of using WordNet at all is lost.
                    for lem in sy.lemmas():
                        for d in lem.derivationally_related_forms():
                            k = d.synset().name()
                            near[k] = max(near.get(k, 0.0), W_RELATED)
                    for t in sy.similar_tos():
                        near[t.name()] = max(near.get(t.name(), 0.0), W_RELATED)
                    for h in sy.hypernyms()[:2]:
                        near[h.name()] = max(near.get(h.name(), 0.0), W_HYPER)
                for n, _sy in keep:
                    near.pop(n, None)
                #: CAP THE EXPANSION. `raise` reaches raise.v.07 ("raise a
                #: spirit") and from there magician.n.01 and incantation.n.01.
                #: Each is cheap alone and there is no end of them; the collapse
                #: this file keeps warning about is what uncapped expansion
                #: looks like.
                for n, w in sorted(near.items(),
                                   key=lambda kv: (-kv[1], kv[0]))[:MAX_RELATED]:
                    out.append((f"s:{n}", w * share))
                self.resolved += 1
            else:
                self.unresolved += 1
        self._memo[word] = out
        return out

    def _support(self, word, syn):
        """How much of this sense the REPO speaks. Bigger is more confident.

        THREE CORRECTIONS OVER COUNTING MATCHING LEMMAS, each one measured on
        L2D where the naive score chose `board` -> control_panel.n.01 (because
        the repo happens to contain the unrelated words `control` and `panel`)
        over the sense a Ludo board actually has:

        1. NORMALISE BY SIZE. `control_panel` contributes two words to match
           against and `table` contributes one, so raw counting hands
           multi-word lemmas a structural advantage that has nothing to do with
           meaning. Divided by sqrt(size) -- sqrt, not size, or a rich synset
           is punished for being rich.
        2. PRICE EACH SUPPORTING WORD BY ITS RARITY. Matching `panel` in a repo
           full of panels is the keyword floor again.
        3. USE THE DEFINITION TOO, at half weight. `board.n.03` is defined as
           "a flat PIECE of..." and `piece` is a Ludo word -- the gloss knew
           what the lemmas did not. Half weight because a definition shares
           function words with everything, and it is corroboration rather than
           evidence.
        """
        lem = set()
        for l in syn.lemmas():
            for p in l.name().lower().replace("_", " ").split():
                if p != word and len(p) >= MIN_PIECE:
                    lem.add(p)
        sup = 0.0
        if lem:
            hit = sum(self.w_of.get(p, 0.0) for p in lem if p in self.vocab)
            sup += hit / math.sqrt(len(lem))
        gloss = {t for t in _WORDS.findall(syn.definition().lower())
                 if len(t) >= 4 and t != word and t not in _GLOSS_STOP}
        if gloss:
            hit = sum(self.w_of.get(t, 0.0) for t in gloss if t in self.vocab)
            sup += W_GLOSS * hit / math.sqrt(len(gloss))
        #: THE SUBJECT FIELD, learned from this repo. See `learn_domains`.
        if self.domain:
            for d in syn.topic_domains():
                sup += W_DOMAIN * self.domain.get(d.name(), 0.0) * _DOMAIN_SCALE
        return sup


#: Words too generic to carry meaning as a capture-name or flow-op SEGMENT.
#: NOT a hardcoded list -- it is computed per corpus in `name_axes` from how
#: many distinct names each segment appears in. `keyword` is in every capture
#: name in every grammar, so it identifies nothing; `repeat` is in one.
GENERIC_SHARE = 0.30


def _dot(q, b):
    """Cosine of two unit-length sparse bags; iterate the smaller one."""
    if len(q) > len(b):
        q, b = b, q
    return sum(v * b.get(a, 0.0) for a, v in q.items())


def split_name(name):
    """`keyword.control.repeat` / `LOOP_BODY` -> ['keyword','control','repeat'].

    One splitter for both, because they are the same kind of thing: a
    dotted-or-underscored English name that somebody chose to describe a
    construct. Neither format is specific to a language.
    """
    out = []
    for part in str(name).replace(".", " ").replace("_", " ").replace("-", " ").split():
        for piece in re.findall(r"[A-Za-z]+", part):
            if len(piece) >= MIN_PIECE:
                out.append(piece.lower())
    return out


def name_axes(names, senses):
    """{name: [(axis, weight)]} for a set of construct names, generics dropped.

    THIS REPLACES THE TWO HAND-WRITTEN TABLES. A capture name and a flow op
    reach the sense axes the same way every other word does -- through
    `Senses.of` -- so there is nothing here that says "repeat means loop", and
    nothing that has to be rewritten for the next language.

    The generic segments are found, not listed: a segment carried by more than
    `GENERIC_SHARE` of the names in the set is describing the SET rather than
    the member (`keyword`, `punctuation`, `control`), and is dropped.
    """
    names = list(names)
    df = Counter()
    for n in names:
        df.update(set(split_name(n)))
    generic = {w for w, k in df.items() if k / max(1, len(names)) > GENERIC_SHARE}
    out = {}
    for n in names:
        pieces = [p for p in split_name(n) if p not in generic]
        if not pieces:
            #: Everything about this name was generic. Keep the last segment
            #: rather than emitting nothing -- it is still the most specific
            #: thing said about it.
            pieces = split_name(n)[-1:]
        acc = {}
        for p in pieces:
            #: EVERY SURVIVING SEGMENT AT FULL WEIGHT. A positional rule was
            #: tried and it is wrong in both directions: the meaningful segment
            #: is LAST in `keyword.control.repeat` and FIRST in `BRANCH_TRUE`,
            #: and no ordering heuristic gets both. idf already prices `true`
            #: near zero and `repeat` well above it, which is the same judgement
            #: made from the corpus instead of from a guess about naming.
            for axis, share in senses.of(p):
                acc[axis] = max(acc.get(axis, 0.0), share)
        out[n] = sorted(acc.items(), key=lambda kv: -kv[1])[:MAX_NAME_AXES]
    return out, sorted(generic)


def capture_names(lang="python", queries_dir=None):
    """token -> capture name, straight out of highlights.scm.

    Still the whole multilingual story: nothing about any language is written
    down here, it is read from the same query files `c2e_scm` already uses.
    Unlike the previous version this does NOT filter to a chosen set of capture
    prefixes -- filtering was another hidden hardcoding, and the >{share} guard
    plus idf already price a capture that every function carries.
    """
    try:
        import c2e_scm as S
        qd = queries_dir or S.find_queries_dir()
        try:
            text = S._read_with_inherits(qd, lang, "highlights.scm")
        except AttributeError:
            #: An older c2e_scm without the inherits loader. Read the one file
            #: rather than losing every construct axis over it -- `cpp` will be
            #: thin (its highlights.scm is one `; inherits: c` line) and that is
            #: worth saying out loud, but thin beats absent.
            with open(os.path.join(qd, lang, "highlights.scm"),
                      encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            print("  sense: c2e_scm has no inherits loader -- construct axes "
                  "come from this language's own highlights.scm only")
        lits, _nodes = S.parse_highlights(text)
    except Exception as ex:                                    # noqa: BLE001
        print(f"  sense: NO CONSTRUCT AXES ({type(ex).__name__}: {ex}). The "
              f"code/report/flow seam is OFF for this run,\n"
              f"         which is a much bigger hole than it looks -- check "
              f"the queries dir before believing any number below.")
        return {}
    out = {}
    for cap, toks in lits.items():
        for t in toks:
            out.setdefault(t.lower(), cap)
    return out


# --------------------------------------------------------------------------- #
class SenseSpace:
    """The corpus projected once; queries projected on demand."""

    def __init__(self, web, root, lang="python", max_share=MAX_SHARE,
                 verbose=True, per_line=True, line_mix=LINE_MIX):
        self.web = web
        self.root = root
        self.max_share = max_share
        self.verbose = verbose
        self.lang = lang
        self.cap_of = {}          # token -> capture name   (built in build())
        self.cap_axes = {}        # capture name -> [(axis, weight)]
        self.op_axes = {}         # flow op -> [(axis, weight)]
        self.bags = {}                     # "rel::func" -> {axis: weight}
        self.lines = {}                    # "rel::func" -> [(lineno, bag)]
        self.per_line = per_line
        self.line_mix = line_mix
        self.idf = {}
        self.senses = None
        self._qmemo = {}

    # -- the corpus ---------------------------------------------------------- #
    def build(self):
        import c2e_web as W
        web = self.web
        t_pieces = Counter()
        rel_of = [os.path.relpath(p, self.root).replace(os.sep, "/")
                  for p in web.files]

        #: The repo's own word pieces. Sense resolution is scored against
        #: THIS, which is what makes the choice repo-grounded.
        for tok in web.vocab:
            if tok[:1].isalpha():
                for piece in W.split_ident(tok):
                    if len(piece) >= MIN_PIECE:
                        t_pieces[piece.lower()] += 1
        self.senses = Senses(t_pieces, self.verbose).learn_domains()

        #: THE SEAM, AND IT IS DYNAMIC NOW. A capture name is English that a
        #: grammar author wrote; a flow op is English that our schema author
        #: wrote. Both go through the same `Senses.of` as an identifier and a
        #: report word, so "loops forever" (report), LOOP_BODY (guess) and
        #: `while` (code, captured as keyword.control.repeat) meet on
        #: s:repeat.v.01 / s:iteration.n.01 because WORDNET says they belong
        #: together -- not because a table here says so.
        self.cap_of = capture_names(self.lang)
        self.cap_axes, cap_generic = name_axes(
            sorted(set(self.cap_of.values())), self.senses)
        try:
            import flow_schema as FS
            ops = sorted(FS.OP_KINDS)
        except Exception:                                      # noqa: BLE001
            ops = []
        self.op_axes, _og = name_axes(ops, self.senses) if ops else ({}, [])
        if self.verbose:
            print(f"  sense: {len(self.cap_axes)} capture name(s) and "
                  f"{len(self.op_axes)} flow op(s) resolved through WordNet, "
                  f"no table")
            if cap_generic:
                print(f"         generic segments dropped as describing the "
                      f"set, not the member: {cap_generic[:8]}")

        # own tokens, per function AND per line
        own = defaultdict(Counter)
        calls = defaultdict(Counter)
        #: PER-LINE. The function bag is a sum over these; keeping the lines
        #: separate is what lets a function be scored by its BEST line instead
        #: of its average one. See `_finish_lines`.
        raw_lines = defaultdict(list)
        for fi, li, seq in web.lines:
            fn = web.func_of(fi).get(li, "")
            if not fn:
                continue
            key = f"{rel_of[fi]}::{fn}"
            here = Counter()
            prev = ""
            for t in seq:
                cap = self.cap_of.get(t)
                if cap:
                    own[key][f"@{cap}"] += 1
                elif t[:1].isalpha():
                    for piece in W.split_ident(t):
                        if len(piece) >= MIN_PIECE:
                            own[key][piece.lower()] += 1
                #: A CALL is `name (`. Cheap, language-neutral enough for the
                #: token stream, and wrong only in ways that cost weight
                #: rather than correctness.
                if t == "(" and prev and prev[:1].isalpha() \
                        and prev not in self.cap_of:
                    calls[key][prev] += 1
                    here[f"!{prev}"] += 1
                prev = t
            for t in seq:
                cap = self.cap_of.get(t)
                if cap:
                    here[f"@{cap}"] += 1
                elif t[:1].isalpha():
                    for piece in W.split_ident(t):
                        if len(piece) >= MIN_PIECE:
                            here[piece.lower()] += 1
            if here:
                raw_lines[key].append((li, here))

        # where is each name defined? -- for the linkage hop
        defines = defaultdict(list)
        for key in own:
            defines[key.split("::")[-1].split(".")[-1]].append(key)

        for key, bag in own.items():
            acc = Counter()
            self._add(acc, bag, W_SELF)

            # ONE HOP OUT: what this function calls.
            for callee, _n in calls[key].most_common(MAX_CALLEES):
                where = defines.get(callee.lower()) or defines.get(callee)
                if not where:
                    #: An unresolved callee is still a WORD, and often the most
                    #: telling one (`parse_timestamp`). It just does not get
                    #: the callee's whole body behind it.
                    self._add(acc, Counter({callee: 1}), W_CALL * 0.5)
                    continue
                if len(where) > 3:
                    continue        # `save` in nine classes identifies nothing
                for w in where:
                    self._add(acc, own[w], W_CALL / len(where))

            # INWARD: the class, its siblings, the module path.
            rel, fn = key.split("::", 1)
            ctx = Counter()
            if "." in fn:
                ctx[fn.split(".")[0]] += 1
            for seg in rel[:-3].split("/"):
                ctx[seg] += 1
            self._add(acc, ctx, W_CONTEXT)

            self.bags[key] = acc

        #: ---- THE MEANING OF EACH LINE -------------------------------------
        #: A line is not a bag of its own words. `board.move(piece, roll)` says
        #: almost nothing on its own -- three short identifiers -- and says a
        #: great deal once `move`, `piece` and `roll` are resolved to what they
        #: are DEFINED as, which is usually in another file. That resolution is
        #: the linkage map, and doing it per line rather than per function is
        #: the difference between "this function mentions timestamps somewhere"
        #: and "THIS LINE is about timestamps".
        if self.per_line:
            for key, rows in raw_lines.items():
                rel, fn = key.split("::", 1)
                ctx = Counter()
                if "." in fn:
                    ctx[fn.split(".")[0]] += 1
                for seg in rel[:-3].split("/"):
                    ctx[seg] += 1
                #: The function's own name belongs to every line in it. A line
                #: inside `validate_timestamp` is partly about validation even
                #: when it reads `i += 1`.
                for piece in W.split_ident(fn.split(".")[-1]):
                    if len(piece) >= MIN_PIECE:
                        ctx[piece.lower()] += 1
                out = []
                for li, here in rows:
                    acc = Counter()
                    plain = Counter({t: n for t, n in here.items()
                                     if not t.startswith("!")})
                    self._add(acc, plain, W_SELF)
                    #: INTERCONNECTING FILE SENSE. Every name this line calls,
                    #: resolved to wherever it is defined -- across files -- and
                    #: added at the linkage decay. This is the one hop, applied
                    #: at line granularity.
                    for t, _n in here.items():
                        if not t.startswith("!"):
                            continue
                        callee = t[1:]
                        where = defines.get(callee.lower()) or defines.get(callee)
                        if not where:
                            self._add(acc, Counter({callee: 1}), W_CALL * 0.5)
                        elif len(where) <= 3:
                            for w in where:
                                self._add(acc, own[w], W_CALL / len(where))
                    self._add(acc, ctx, W_CONTEXT)
                    if acc:
                        out.append((li, acc))
                if out:
                    self.lines[key] = out

        self._finish(len(self.bags))
        return self

    def _add(self, acc, counts, weight):
        for tok, n in counts.items():
            if tok.startswith("@"):
                #: A CONSTRUCT, resolved to the same sense axes as words.
                w = weight * (1.0 + math.log(n))
                for axis, share in self.cap_axes.get(tok[1:], ()):
                    acc[axis] += w * share
                continue
            #: SUBLINEAR. A function saying `path` forty times is not forty
            #: times more about paths.
            w = weight * (1.0 + math.log(n))
            for axis, share in self.senses.of(tok):
                acc[axis] += w * share

    def _finish(self, n_docs):
        df = Counter()
        for bag in self.bags.values():
            df.update(bag.keys())
        #: THE CONSTRUCT AXES ARE EXEMPT FROM THE DROP, AND MEASURING SAID SO.
        #: On L2D the first build kept 2 of them: `keyword.return` is in ~90%
        #: of functions and `keyword.conditional` in most, so the share guard
        #: deleted the very axes that unify the report, the guessed flow and
        #: the code. There are only a dozen of them and idf already prices a
        #: common one near zero, which is the correct treatment -- the guard
        #: exists for the thousands of literal axes, where a frequent one is
        #: pure cost.
        #: THE GUARD APPLIES TO LITERAL AXES ONLY. Measured, and it went the
        #: other way the first time: a flat >20% drop deleted the sense axes
        #: that unify the report, the guessed flow and the code, because
        #: `return` really is in 90% of functions. The fix is not to exempt a
        #: hand-picked family -- it is to notice that idf ALREADY prices a
        #: 90%-coverage axis at ~0.1, which is the correct treatment. The hard
        #: drop exists for the thousands of `r:` axes, where a frequent one is
        #: pure cost and pure noise.
        drop = {a for a, k in df.items()
                if k / max(1, n_docs) > self.max_share
                and a.startswith("r:")}
        for bag in self.bags.values():
            for a in drop & set(bag):
                del bag[a]
        self.idf = {a: math.log(n_docs / k) for a, k in df.items()
                    if a not in drop}
        for bag in self.bags.values():
            norm = math.sqrt(sum((v * self.idf.get(a, 0.0)) ** 2
                                 for a, v in bag.items())) or 1.0
            for a in list(bag):
                bag[a] = bag[a] * self.idf.get(a, 0.0) / norm
        #: THE LINES USE THE FUNCTION-LEVEL idf ON PURPOSE. A per-line idf
        #: would price by "how many LINES contain this", and almost every axis
        #: is rare by that measure -- 16,000 lines, most axes on a handful --
        #: so everything would look discriminative and nothing would rank. What
        #: we want to know is how rare an axis is among the things being
        #: RANKED, and the things being ranked are functions.
        n_lines = 0
        for key, rows in self.lines.items():
            kept = []
            for li, bag in rows:
                sq = 0.0
                trim = {}
                for a, v in bag.items():
                    w = v * self.idf.get(a, 0.0)
                    if w:
                        trim[a] = w
                        sq += w * w
                if not trim:
                    continue
                if len(trim) > MAX_LINE_AXES:
                    trim = dict(sorted(trim.items(),
                                       key=lambda kv: -abs(kv[1]))[:MAX_LINE_AXES])
                    sq = sum(v * v for v in trim.values())
                norm = math.sqrt(sq) or 1.0
                kept.append((li, {a: v / norm for a, v in trim.items()}))
                n_lines += 1
            self.lines[key] = kept
        if self.verbose:
            kinds = Counter(a.split(":", 1)[0] for a in self.idf)
            stems = sum(1 for a in self.idf if a.endswith("~"))
            nl = sum(len(v) for v in self.lines.values())
            print(f"  sense: {n_docs:,} functions, {len(self.idf):,} axes kept "
                  f"({kinds.get('s', 0):,} sense / "
                  f"{kinds.get('r', 0) - stems:,} literal / {stems:,} stem), "
                  f"{len(drop):,} literal axes dropped for covering "
                  f">{self.max_share:.0%}")
            if self.per_line:
                print(f"         per-line meaning: {nl:,} lines projected "
                      f"through the linkage map, best line worth "
                      f"{self.line_mix:.0%} of a function's score")
            if self.senses:
                print(f"         words resolved to a sense "
                      f"{self.senses.resolved:,}, left literal "
                      f"{self.senses.unresolved:,}", flush=True)

    # -- the query ----------------------------------------------------------- #
    def query(self, words, landed=None, flow_ops=(), extra=()):
        """The report, its LANDED expansion, and the guessed flow -- one bag.

        `landed` is the point the design turns on. It is the report already
        expanded through the project dictionary, carrying its landing weights
        (1.0 rule one, 0.9 the repo speaks it, 0.7 x sim through WordNet), so
        BOTH sides have been through the same corpus before they meet. Compare
        raw English against repo-grounded code and the asymmetry we are trying
        to remove is still there.
        """
        import c2e_web as W
        acc = Counter()
        seen = set()

        def put(word, weight):
            word = str(word).lower()
            if len(word) < MIN_PIECE or (word, weight) in seen:
                return
            seen.add((word, weight))
            for axis, share in self.senses.of(word):
                acc[axis] += weight * share

        for w in words:
            put(w, 1.0)
            for piece in W.split_ident(str(w)):
                put(piece, 0.9)
        for w in extra:
            put(w, 0.8)
        for tok, lw in (landed or {}).items():
            if lw < 0.5:
                continue          # the keyword floor is not evidence
            if tok[:1].isalpha():
                for piece in W.split_ident(tok):
                    put(piece, float(lw))

        #: THE GUESSED FLOW, through the same door. `LOOP_BODY` splits to
        #: ['loop','body'], `body` is dropped as a generic segment across the
        #: op set, and `loop` resolves to the sense axes that `while` -- via
        #: keyword.control.repeat -> 'repeat' -> repeat.v.01 -- also reaches.
        #: The report saying "loops forever" gets there through `put` above.
        #: Three routes, one coordinate, and no table anywhere.
        for op in flow_ops:
            for axis, share in self.op_axes.get(op, ()):
                acc[axis] += 0.6 * share

        out = {a: v * self.idf.get(a, 0.0) for a, v in acc.items()
               if a in self.idf}
        norm = math.sqrt(sum(v * v for v in out.values())) or 1.0
        return {a: v / norm for a, v in out.items()}

    def similarity(self, qbag, key):
        """How much this function means what the report means.

        THE WHOLE FUNCTION AND ITS BEST LINE ARE DIFFERENT QUESTIONS, and a bug
        is a property of a LINE. Score a 200-line function as one bag and the
        one line that is about timestamps is averaged against 199 that are not;
        the signal is real and the mean destroys it. Score it by its best line
        alone and a function is judged on its most flattering moment, which
        rewards any long function containing one lucky line.

        So: both, mixed. `line_mix` is the share given to the best line. 0.0 is
        the old function-only behaviour and the flag to compare against.
        """
        bag = self.bags.get(key)
        if not bag or not qbag:
            return 0.0
        whole = _dot(qbag, bag)
        if not self.line_mix or key not in self.lines:
            return float(whole)
        best = 0.0
        for _li, lb in self.lines[key]:
            v = _dot(qbag, lb)
            if v > best:
                best = v
        return float((1.0 - self.line_mix) * whole + self.line_mix * best)

    def best_line(self, qbag, key):
        """(lineno, score) of the line that means it most -- or (None, 0.0).

        This is the answer the product actually wants. Phase 2 hands an LLM a
        ranked list of functions; handing it the line to look at first inside
        each one costs nothing extra, because the score was already computed
        per line to produce the ranking.
        """
        best, at = 0.0, None
        for li, lb in self.lines.get(key, ()):
            v = _dot(qbag, lb)
            if v > best:
                best, at = v, li
        return at, float(best)

    def explain_line(self, qbag, key, n=6):
        """The axes that made the best line the best line."""
        li, _s = self.best_line(qbag, key)
        if li is None:
            return li, []
        lb = dict(self.lines[key]).get(li, {})
        both = sorted(((v * lb.get(a, 0.0), a) for a, v in qbag.items()),
                      reverse=True)
        return li, [(a, round(sc, 4)) for sc, a in both[:n] if sc > 0]

    def explain(self, qbag, key, n=8):
        """The axes that produced the score, largest first. The whole point of
        a sparse space is that this question has an answer."""
        bag = self.bags.get(key) or {}
        both = sorted(((v * bag.get(a, 0.0), a) for a, v in qbag.items()),
                      reverse=True)
        return [(a, round(s, 4)) for s, a in both[:n] if s > 0]
