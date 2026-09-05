"""memweb -- a token web and scorer FOR MEMORIES, separate from c2e_index.

WHY A SECOND ONE

`c2e_index` is the code index. Its shape is a fact about code: the unit is a
function, `whole` links a snake_case piece to the identifier that contains it,
`oddity` rewards syntactic rarity. Memories are prose records. The unit is the
RECORD, there are no functions, and most of the identifiers are gone. Tuning
the code scorer until memories retrieve well would move numbers that the bug
benchmark also reads, so this is its own file with its own knobs, and nothing
here is imported by the engine.

WHAT IS THE SAME, DELIBERATELY

The method, not the constants:

  * a dictionary built FROM THE CORPUS, not from the query;
  * a sliding window of n terms over every record, so a token knows which
    tokens keep it company -- this is what lets a query word reach a record
    that never contains it;
  * scoring the small unit (a line) and POOLING it into the big unit
    (the record) as sum / count^p, because agreement spread over several
    lines is the signal, and a single lucky line is not;
  * a gate is fatal and a bonus is not: expansion and pooling only reorder.

NOTHING HERE IS TUNED FOR ONE CORPUS. Every threshold is a fraction of a
measured corpus statistic, or a parameter with a documented default.
"""
import math
import os
import re
from collections import Counter, defaultdict

#: A prose tokeniser still has to survive code. Memories about software carry
#: `c2e_web`, `pool_p`, `Aeve_web` -- one identifier that no split of the
#: query will ever equal, and several pieces that it will.
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\d+")
_CAMEL = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z0-9]*|[a-z0-9]+")


def pieces(word):
    """`pool_p` -> pool, p. `AeveWeb` -> aeve, web. A word with no seam
    yields itself once, so callers need no special case."""
    out = []
    for part in word.split("_"):
        if not part:
            continue
        out.extend(m.group(0).lower() for m in _CAMEL.finditer(part))
    return out or [word.lower()]


def tokenize(text):
    """Tokens of one line: the whole word AND its pieces, both.

    Keeping only pieces loses `func_p` as a thing you can ask for; keeping
    only wholes means `pool_p` and `pooling` share nothing. Emitting both
    costs one extra id per seamed word and is what makes `whole` -- the
    piece-to-identifier link -- exist on prose at all.
    """
    out = []
    for m in _WORD.finditer(text):
        w = m.group(0)
        lw = w.lower()
        out.append(lw)
        ps = pieces(w)
        if len(ps) > 1 or ps[0] != lw:
            out.extend(ps)
    return out


class Address:
    """WHERE A MEMORY PHYSICALLY IS, and which part of it.

    The dictionary's value resolves to one of these, not to a blob held in
    memory: folder (mirroring the project's own tree), the write event, the
    record, and the segment inside it. The record id is the identity -- the
    folder is an attribute, so moving or renaming a project folder rewrites
    addresses instead of orphaning memories.
    """

    __slots__ = ("folder", "batch", "record", "segment")

    def __init__(self, folder, batch, record, segment="text"):
        self.folder = folder or "_general"
        self.batch = batch or ""
        self.record = record
        self.segment = segment

    def __str__(self):
        return "%s/%s/%s#%s" % (self.folder, self.batch, self.record,
                                self.segment)

    @staticmethod
    def parse(s):
        head, _, seg = s.partition("#")
        parts = head.split("/")
        return Address("/".join(parts[:-2]), parts[-2], parts[-1],
                       seg or "text")


class TempDict:
    """ONE MEMORY'S OWN DICTIONARY, before it joins the main one.

    Written as a separate object rather than as a few locals inside `add`
    because it is a real stage of the write path, not an implementation
    detail: it is what makes writing incremental, and it is the only point at
    which a new memory can be compared with the store it is about to join.
    """

    __slots__ = ("doc_id", "text", "batch", "addr", "df", "toks")

    def __init__(self, doc_id, batch=None, addr=None):
        self.doc_id = doc_id
        self.text = ""
        self.batch = batch
        self.addr = addr
        self.df = Counter()
        self.toks = set()

    def take(self, text, window=6):
        self.text = text
        for ln in text.splitlines():
            ts = tokenize(ln)
            for t in set(ts):
                self.df[t] += 1
            self.toks.update(ts)
        return self


class Web:
    """The corpus dictionary: tokens, their rarity, their company, and --
    since this file is the memory index and shares nothing with the code
    index the bug benchmark reads -- the postings and addresses too."""

    def __init__(self, window=6, min_ctx=2):
        #: HOW MANY TERMS THE WINDOW SEES. The code side reads a line, which
        #: is already a bounded unit. Prose lines run long, so the window is
        #: measured in TOKENS and slid, exactly like the n-term pass.
        self.window = window
        #: a pair seen once is a coincidence; the floor is what stops the
        #: dictionary from becoming a copy of the corpus.
        self.min_ctx = min_ctx
        self.docs = []            # [(doc_id, [line, ...])]
        #: the record's OWN tags, whatever the writer put there. Never
        #: derived here: a tag the indexer invented from term frequency is a
        #: copy of the body, and gives lexical search a free ride it will not
        #: have in production.
        self.tags = {}
        #: EXPLICIT LINKS between records, injected by whoever writes the
        #: memory: `Links: 00042 00317`. A written link is a fact about the
        #: corpus that no amount of reading the text can recover -- two
        #: records about the same thread often share almost no vocabulary,
        #: because the second one is about what HAPPENED, not about what the
        #: first one described. That is exactly the case lexical retrieval
        #: cannot reach and a link can.
        self.links = {}
        self.lines = []           # [(doc_ix, line_ix, [tok, ...])]
        #: THE DICTIONARY. token -> [(line_ix, batch_ix), ...].
        #:
        #: This is the merge of what used to be two things: the token web and
        #: the store. A posting is what a word actually points AT -- the line
        #: it occurred in, and the write event that produced it -- so the
        #: metadata a query wants to weigh with (`active_files`, `prompt_id`,
        #: `linkers`) is reachable from the word, not from a second lookup.
        #:
        #: It stays TWO INTS. Everything shared by a write event lives once in
        #: `self.batches[batch_ix]`; copying it per word would multiply one
        #: fact by the number of words in the memory.
        #:
        #: It also lets the scorer skip lines no query token occurs in.
        #: MEASURED, and smaller than it sounds: on the 10k corpus a vague
        #: query's landed tokens still occur in 53% of all lines, because the
        #: query's own words include the corpus's commonest ones, so the net
        #: gain over scanning is about 1.1x. Dropping `self.top` from
        #: candidate generation would take it to 25%, but that is a GATE -- a
        #: record whose only match is a common word would stop being scored --
        #: so it is not done here and would have to be measured first.
        self.post = defaultdict(list)
        #: doc_id -> ADDRESS. Where the memory physically is, and in which
        #: part: folder / batch / record # segment. The dictionary's value
        #: resolves through here to a place on disk, not to a blob in memory.
        self.addr = {}
        #: write events, deduplicated. doc_id -> batch_ix, and the table.
        self.batches = []
        self.batch_ix = {}
        self.doc_batch = {}
        self.df = Counter()       # token -> documents containing it
        self.ldf = Counter()      # token -> lines containing it
        self.ctx = defaultdict(Counter)   # token -> neighbour -> count
        self.n_docs = 0

    # ---------------------------------------------------------------- build

    def add(self, doc_id, text, batch=None, addr=None):
        """Index one memory.

        THE TEMP DICTIONARY. A memory is tokenised into its own small
        dictionary first and that dictionary is then merged into the main one.
        Two reasons, both structural rather than performance:

          * it is what makes the write path INCREMENTAL. The old build was
            all-or-nothing over the whole corpus, so a store could not be
            added to without being rebuilt.
          * the temp dictionary is the only moment the new memory and the
            existing one can be compared. `Web.novelty` reads it to say how
            much of this memory's rare vocabulary the store already holds,
            which is the measured cause of records becoming confusable, and
            it costs nothing extra because the tokens are already in hand.
        """
        temp = TempDict(doc_id, batch=batch, addr=addr)
        temp.take(text, self.window)
        return self.merge(temp)

    def merge(self, temp):
        """Fold a temp dictionary into the main one."""
        doc_id, text = temp.doc_id, temp.text
        if temp.batch is not None:
            bx = self.batch_ix.get(temp.batch.id)
            if bx is None:
                bx = len(self.batches)
                self.batch_ix[temp.batch.id] = bx
                self.batches.append(temp.batch)
            self.doc_batch[doc_id] = bx
        else:
            bx = -1
        if temp.addr:
            self.addr[doc_id] = temp.addr
        lines = [ln for ln in text.splitlines()]
        self.docs.append((doc_id, lines))
        for ln in lines:
            k, _, v = ln.partition(":")
            key = k.strip().strip("*#").lower()
            if key == "tags":
                self.tags[doc_id] = v.strip().strip("*").strip()
            elif key == "links":
                self.links[doc_id] = [x for x in v.replace(",", " ").split() if x]
        di = len(self.docs) - 1
        seen_doc = set()
        #: A RECORD'S OWN ID IS NOT VOCABULARY. Corpora routinely print the
        #: id in a header (`# Memory 00015`), which puts 10,000 junk tokens in
        #: the dictionary and lets a record be retrieved by its own name. The
        #: id is identity, and identity is not something a question can ask
        #: for. General: it drops whatever this record is called, in any
        #: corpus, without naming a format.
        own = set(tokenize(str(doc_id)))
        for li, ln in enumerate(lines):
            toks = [t for t in tokenize(ln) if t not in own]
            if not toks:
                continue
            gi = len(self.lines)
            self.lines.append((di, li, toks))
            for t in set(toks):
                self.ldf[t] += 1
                #: EVERY word, no stop list and no part-of-speech test -- both
                #: are per-language and would end multilingual support. A word
                #: that is everywhere is handled where it always was, by
                #: document frequency in `finish`.
                self.post[t].append((gi, bx))
            seen_doc.update(toks)
            #: THE SLIDING WINDOW. Every token learns the tokens that sit
            #: within `window` positions of it, in either direction. This is
            #: the whole dictionary: no parse, no grammar, no model.
            n = len(toks)
            for i, t in enumerate(toks):
                lo = max(0, i - self.window)
                hi = min(n, i + self.window + 1)
                c = self.ctx[t]
                for j in range(lo, hi):
                    if j != i:
                        c[toks[j]] += 1
        for t in seen_doc:
            self.df[t] += 1
        self.n_docs += 1

    def finish(self):
        """Drop the once-seen company and the tokens that are everywhere."""
        #: A TOKEN IN MOST RECORDS CARRIES NO INFORMATION, and on a corpus
        #: about one subject that includes the subject's own name. The cut is
        #: a FRACTION of the corpus, never a stop-word list, so it moves with
        #: whatever corpus it is given.
        self.top = {t for t, d in self.df.items() if d > 0.35 * self.n_docs}
        for t in list(self.ctx):
            c = self.ctx[t]
            for k in [k for k, v in c.items() if v < self.min_ctx or k in self.top]:
                del c[k]
            if not c:
                del self.ctx[t]
        return self

    def novelty(self, temp):
        """How much of a pending memory's rare vocabulary the store lacks.

        1.0 = nothing like it is stored; 0.0 = every distinctive word is
        already here, i.e. it will be confusable with what it joins. A
        DIAGNOSTIC: nothing is rejected or merged on the strength of it. The
        measured write-path win came from competing records becoming less
        confusable, and that was achieved blind -- this makes it a number.
        """
        if not self.n_docs:
            return 1.0
        cut = 0.10 * self.n_docs
        rare = [t for t in temp.toks if 0 < self.df.get(t, 0) <= cut]
        new = [t for t in temp.toks if t not in self.df]
        d = len(rare) + len(new)
        return (len(new) / float(d)) if d else 0.0

    def resolve(self, posting):
        """A POSTING -> the address of the memory it points at.

        The spec is that the dictionary's value holds the address of the
        actual place of the memory. The stored value is two ints, because
        copying a full address per word would multiply one fact by the number
        of words in the memory; this is the accessor that makes the value mean
        what it is supposed to mean.

        Returns (Address, Batch or None).
        """
        gi, bx = posting
        di, _, _ = self.lines[gi]
        doc_id = self.docs[di][0]
        return (self.addr.get(doc_id),
                self.batches[bx] if 0 <= bx < len(self.batches) else None)

    def where(self, token):
        """Every place a word occurs, as (address, batch). The dictionary read
        the way the design describes it."""
        return [self.resolve(p) for p in self.post.get(token, ())]

    def candidates(self, landed):
        """Line indices any landed token actually occurs in.

        Scoring the rest is provably pointless: `line_score` returns 0.0 for a
        line with no landed token, and the run bonus only carries a fraction
        of a neighbour's score, so a zero line contributes zero either way.
        Exact, not an approximation. It is also not much of a saving on
        vague queries: see the note on `post`.
        """
        out = set()
        for t in landed:
            for gi, _ in self.post.get(t, ()):
                out.add(gi)
        return out

    # --------------------------------------------------------------- rarity

    def idf(self, t):
        d = self.df.get(t, 0)
        if not d:
            return 0.0
        return math.log((self.n_docs + 1.0) / (d + 0.5))

    def weight(self, t):
        """Structural weight. Prose has no syntax classes, so the only thing
        left to weigh is SHAPE: a seamed or long word was chosen, a short one
        mostly wasn't. Bounded, so it can reorder but never dominate idf."""
        return 1.0 + 0.25 * (len(t) >= 8) + 0.25 * ("_" in t)

    # ------------------------------------------------------------ expansion

    def expand(self, qtoks, keep=12, decay=0.45):
        """GENERATE the query's neighbourhood from the corpus dictionary.

        A query says "the chopping bug that ruined the component files". The
        corpus says `splitext`, `extension`, `rel`. No shared word, and BM25
        scores zero. The window dictionary already knows that whatever the
        corpus calls chopping keeps company with the corpus's own words, so
        the expansion walks one step out from every query token and admits
        the company that is RARE -- common company is what every record has.

        Returns {token: closeness}, query tokens at 1.0 and generated ones
        below, so nothing generated can outrank something actually asked for.
        """
        landed = {}
        for t in qtoks:
            if t in self.df:
                landed[t] = 1.0
        pool = Counter()
        for t in qtoks:
            c = self.ctx.get(t)
            if not c:
                continue
            tot = sum(c.values()) or 1
            for n, k in c.items():
                if n in landed:
                    continue
                #: pointwise-ish: how much MORE does this neighbour appear
                #: next to the query token than it does in the corpus at
                #: large. A neighbour of everything scores near zero.
                p_here = k / tot
                p_any = (self.df.get(n, 1)) / self.n_docs
                pool[n] += p_here * math.log(1.0 + p_here / max(p_any, 1e-9)) * self.idf(n)
        for n, s in pool.most_common(keep):
            if s <= 0:
                break
            landed[n] = decay * min(1.0, s)
        return landed


class Scorer:
    """Score lines, then pool them into records."""

    def __init__(self, web, ctx=1, pool_p=0.5, min_frac=0.0, boiler=True,
                 gen_cap=0.5):
        self.web = web
        #: coverage and scoring see the line PLUS this many neighbours.
        self.ctx = ctx
        #: sum / count^p over the record. 0 = sum (longest record wins),
        #: 1 = mean (a one-line record with one lucky token wins).
        self.pool_p = pool_p
        #: a gate, so it stays off unless asked for.
        self.min_frac = min_frac
        self.boiler = boiler
        #: how much of a line's own query score the generated tokens may add.
        self.gen_cap = gen_cap

    def line_score(self, toks, landed, gen=None):
        """`landed` is what the query said. `gen` is what the corpus
        dictionary GUESSED it might also have meant.

        MEASURED, and the reason the two are separate arguments: summed into
        one pool, generated tokens cost a top-1 and two top-10 on a 12-query
        set. Half a dozen neighbours-of-neighbours at 0.45 each outweigh the
        one word the user actually typed, so the record that merely SOUNDS
        like the neighbourhood beats the record that is about it.

        So the generated half is capped at `gen_cap` times the asked-for
        half, and contributes nothing at all to a line the query did not
        reach. It reorders. It cannot carry a line on its own.
        """
        w = 0.0
        hit = 0
        for t in set(toks):
            c = landed.get(t)
            if c:
                w += c * min(self.web.idf(t), 6.0) * self.web.weight(t)
                hit += 1
        if not hit:
            return 0.0
        if gen:
            g = 0.0
            for t in set(toks):
                c = gen.get(t)
                if c and t not in landed:
                    g += c * min(self.web.idf(t), 6.0) * self.web.weight(t)
            w += min(g, self.gen_cap * w)
        #: LENGTH IS NOT EVIDENCE. Same shape as the code side: a soft
        #: divisor, not a hard normalisation, so a long line that really does
        #: match is not punished into nothing.
        w /= 1.0 + 0.06 * len(toks)
        if self.boiler:
            #: A LINE EVERY RECORD HAS SAYS NOTHING ABOUT WHICH RECORD.
            #: Headers, separators, the corpus's own template. Measured as
            #: the rarity of the line's own tokens, not as a list of them.
            rare = sum(1 for t in set(toks) if self.web.ldf.get(t, 0) <= 0.10 * len(self.web.lines))
            w *= 0.5 + 0.5 * (rare / max(1, len(set(toks))))
        return w

    def run(self, landed, keep=20, admit=None, gen=None):
        """`admit` is the set of tokens ALLOWED TO MAKE A RECORD A CANDIDATE.

        MEASURED: letting locally-generated tokens admit records cost 1 top-1
        and 2 top-10 on a 12-query set -- a record with several weak
        neighbours-of-neighbours outscored the record that held the word the
        user actually typed. The window dictionary is a guess about the
        corpus, not a statement about the query, so it gets to REORDER and
        nothing more. A translation from a model, which is a statement about
        the query, belongs in `admit` alongside the query's own tokens.
        """
        #: POSTING-DRIVEN. Only lines a landed token occurs in are scored;
        #: the run bonus then needs each scored line's NEIGHBOURS, so the
        #: window around every candidate is included at score 0 and picks up
        #: its bump. Identical output to scanning the corpus, and it touches
        #: a fraction of it.
        cand = self.web.candidates(landed)
        if gen:
            cand |= self.web.candidates(gen)
        if self.ctx:
            wide = set()
            for gi in cand:
                for d in range(1, self.ctx + 1):
                    wide.add(gi - d)
                    wide.add(gi + d)
            cand |= {g for g in wide if 0 <= g < len(self.web.lines)}
        per_line = []
        for gi in sorted(cand):
            di, li, toks = self.web.lines[gi]
            per_line.append((di, li, toks, self.line_score(toks, landed, gen),
                             gi))

        #: RUNS. Neighbouring lines that both score are one piece of evidence
        #: about a passage, not two about two lines. Carrying a fraction of a
        #: neighbour's score sideways is the prose analogue of the span
        #: bonus, and it is a bonus: it cannot admit a record with no hit.
        if self.ctx:
            #: neighbours are found by GLOBAL line index, not by position in
            #: a filtered list -- the filtered list has holes in it.
            at = {gi: k for k, (_, _, _, _, gi) in enumerate(per_line)}
            bumped = []
            for (di, li, toks, s, gi) in per_line:
                if s <= 0:
                    bumped.append((di, li, toks, s))
                    continue
                extra = 0.0
                for d in range(1, self.ctx + 1):
                    for gj in (gi - d, gi + d):
                        k = at.get(gj)
                        if k is not None and per_line[k][0] == di:
                            extra += 0.25 * per_line[k][3] / d
                bumped.append((di, li, toks, s + extra))
            per_line = bumped
        else:
            per_line = [(a, b, c, d) for (a, b, c, d, _) in per_line]

        ok = None
        if admit is not None:
            ok = set()
            for (di, li, toks, s) in per_line:
                if any(t in admit for t in toks):
                    ok.add(di)

        agg = defaultdict(lambda: [0.0, 0])
        best = {}
        for (di, li, toks, s) in per_line:
            if s <= 0 or (ok is not None and di not in ok):
                continue
            a = agg[di]
            a[0] += s
            a[1] += 1
            if s > best.get(di, (0.0, 0))[0]:
                best[di] = (s, li)
        out = []
        for di, (tot, cnt) in agg.items():
            sc = tot / (cnt ** self.pool_p) if cnt else 0.0
            out.append((sc, self.web.docs[di][0], cnt, best.get(di, (0, 0))[1]))
        out.sort(key=lambda x: -x[0])
        return out[:keep]


def shortlist(web, sc, qtoks, channels=(), keep=5, follow=None):
    """THE POOL, AS ID + TAGS. This is what a model is shown.

    Retrieval here is not ranking, it is ADMISSION -- the same split the code
    side makes between phase 1 (presence) and phase 2 (rank). A question can
    need several memories, so the shortlist is not an answer and does not try
    to be one: it is a small set the model can read cheaply and ask for by id.

    Links are followed by default (see below). Each channel is an
    independent {token: closeness} view of the query --
    the query's own words, and a model's translation of them into the
    corpus's words. Each contributes its OWN top `keep`, and the pools are
    UNIONED. Merging them into one score instead lets a channel with many
    weak tokens drown the channel with one right one; measured, the union
    reached every gold record at keep=5 where the merged form reached 9 of
    12.
    """
    pools = []
    for ch in channels or ({t: 1.0 for t in qtoks if t in web.df},):
        if ch:
            pools.append(sc.run(ch, keep=keep))
    #: LINKS ARE A CHANNEL, NOT A RESCORE. A linked record is admitted
    #: because a record that scored named it, so it enters at the position
    #: its NAMER earned -- not by a score of its own, which it does not have.
    #: Same union discipline as every other channel: it can add, never
    #: displace, and it cannot exclude anything.
    #: MANDATORY. A written link is not a hint to be enabled -- it is the only
    #: statement in the store that two records belong to one thread, and the
    #: record it names is routinely one that shares no vocabulary with the
    #: question. Measured: as an opt-in it did nothing, because nothing opted
    #: in. `follow=0` still turns it off for an ablation; the DEFAULT follows
    #: every link a pooled record declares. A store with no links is
    #: unaffected -- `web.links` is empty and this costs one dict lookup.
    if follow is None:
        follow = max((len(v) for v in web.links.values()), default=0)
    linked = []
    if follow and pools and web.links:
        have = {d for p in pools for _, d, _, _ in p}
        for p in pools:
            for s_, d, _, _ in p:
                for other in web.links.get(d, ())[:follow]:
                    if other not in have:
                        have.add(other)
                        linked.append((s_, other, 0, 0))

    seen, out = set(), []
    #: interleave the SCORED channels, so no channel is truncated away by
    #: another's length.
    for i in range(keep):
        for p in pools:
            if i < len(p) and p[i][1] not in seen:
                seen.add(p[i][1])
                out.append((p[i][1], p[i][0]))
    #: LINKED RECORDS COME AFTER, NOT INTERLEAVED. A linked record has no
    #: score of its own; interleaving it as a fourth channel handed it a
    #: third of the top slots and, where links are dense, that displaced
    #: scored evidence -- measured as a LOSS. Appended, it can only fill
    #: positions the scored channels did not want, which is what "a bonus
    #: cannot move presence" means when the bonus has no score.
    for s_, d, _, _ in linked:
        if d not in seen:
            seen.add(d)
            out.append((d, s_))
    return [(doc_id, web.tags.get(doc_id, ""), round(s, 4)) for doc_id, s in out]


def coactivation_links(web, sc, per=2, channels=None):
    """LINKS WRITTEN BY RETRIEVAL, AT WRITE TIME.

    A link is not sequence and it is not similarity. When a memory is written,
    the store retrieves what is relevant to it -- from anywhere in the history,
    a thousand records back if that is where it is -- and whatever came back
    was, by definition, in play for that turn. THAT is what gets linked, both
    ways: the new record names what it drew on, and what it drew on gains the
    new record.

    So the graph is a record of what the store has actually used together, and
    it grows denser exactly where the user keeps returning. Nothing here reads
    the future: record i may only link to records written before it.

    `channels` lets the caller link on the same query views retrieval uses
    (bridge terms included); by default the record's own tokens.
    """
    order = [d for d, _ in web.docs]
    pos = {d: i for i, d in enumerate(order)}
    for i, doc_id in enumerate(order):
        if not i:
            continue
        toks = []
        for ln in web.docs[i][1]:
            toks += tokenize(ln)
        if not toks:
            continue
        landed = (channels(doc_id) if channels else
                  {t: 1.0 for t in set(toks) if t in web.df})
        if not landed:
            continue
        got = 0
        for _, other, _, _ in sc.run(landed, keep=per * 8):
            if pos.get(other, 0) >= i:          #: written later -- not yet real
                continue
            web.links.setdefault(doc_id, [])
            web.links.setdefault(other, [])
            if other not in web.links[doc_id]:
                web.links[doc_id].append(other)
            if doc_id not in web.links[other]:
                web.links[other].append(doc_id)
            got += 1
            if got >= per:
                break
    return web


def load_dir(path, web=None):
    web = web or Web()
    for name in sorted(os.listdir(path)):
        p = os.path.join(path, name)
        if os.path.isfile(p):
            #: THE RECORD ID IS THE STEM, NOT THE FILENAME.
            #:
            #: `fts.build` keys on the stem, so keying on `00116.md` here made
            #: every filtered pool come back EMPTY -- no error, no warning, an
            #: intersection of two id spaces that never overlap. It stayed
            #: hidden for a whole session because every measurement stripped
            #: the extension by hand at the call site, which is exactly the
            #: kind of fix that hides the bug instead of removing it.
            #:
            #: One definition of a record's id, in one place.
            web.add(os.path.splitext(name)[0],
                    open(p, encoding="utf-8", errors="replace").read())
    return web.finish()
