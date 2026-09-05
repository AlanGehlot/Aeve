"""memarch -- the storage architecture over memweb.

memweb answers "which records match this query". It has no opinion about
where a record lives, what produced it, or what changed when it was written.
This file adds exactly that, and nothing else: it does not re-implement the
index, the scorer, the union discipline or the links. Those are imported.

WHAT IS ADDED, AND WHY EACH ONE IS SHAPED THE WAY IT IS

  * SEGMENTS. A record is not one blob. Prose, tool calls, tool logs and a
    diff have completely different token statistics -- logs are paths and
    hashes, diffs are identifiers, prose is words. Sharing one dictionary
    makes every record that ran the same tool look like every other, which is
    the "everything seems the same" problem at its source. So each segment
    gets its OWN Web. They are then separate channels, which is a mechanism
    memweb already has and has measured.

  * BATCH. One write event. `active_files`, `prompt_id`, `diff`, `path` and
    the links it created live here once, and a record points at it. Keeps the
    posting narrow and stops the same metadata being copied per record.

  * ATTRIBUTES vs CHANNELS. `active_files`, `prompt_id`, `path` are IDENTITY:
    they can confirm a record but cannot be scored against a question. `diff`
    carries CONTENT, so it can. Attributes therefore boost; the diff is a
    channel. Blurring the two is what would let four correlated fields of one
    batch act like four witnesses.

  * MAX, NOT PRODUCT, over attributes. Every field of a batch comes from one
    write event. They are one thing observed several ways, so multiplying
    them compounds a single piece of evidence. This is an argument about what
    the data IS, not a measured result -- ATTR_W defaults to 0 (off) and the
    magnitude is unmeasured.

  * ONLY GOES UP. A boost is `1 + (w-1)*x` with x >= 0, so a record with no
    attribute evidence scores exactly as it did before. Nothing that used to
    be admitted can be pushed out by rescaling its competitors. This is
    arithmetic, not a finding, and it is what makes the boost non-fatal.

  * NO GATES ANYWHERE. The folder is a channel, never a restriction. The path
    is display and a weak channel, never a funnel. A superseded record is
    MARKED, never removed. The only filter in the pipeline is the
    all-but-one FTS filter that memweb already measured.

  * NO STOPWORD LIST, NO POS TAGGER. Both are per-language and would kill
    multilingual support. Function words are handled where they were always
    handled: document frequency. `Web.finish()` already drops tokens in more
    than 35% of records, in whatever language they are.

NOTHING HERE IS TUNED FOR ONE CORPUS OR ONE PROJECT. The folder tree is read
from whatever project is loaded; no path, name or extension is hardcoded.
"""
import json
import os
import re
from collections import Counter, defaultdict

import memweb
from memweb import Scorer, Web, tokenize

#: The segments a record may carry. `text` is the only one that is always
#: present and the only one returned by default; the rest are pulled on
#: demand by the reader. Adding a segment here is enough to index it.
#: `nouns` is indexed but never pulled: it is what a memory says it is ABOUT,
#: not content a reader would want to read. A prefix inside the text space was
#: tried first and was wrong twice over -- the tokeniser splits on the hyphen,
#: so `noun-flush` indexed as `noun` plus `flush` and doubled every posting.
#: A segment has its own dictionary by construction, which is what the noun
#: space needed in the first place.
SEGMENTS = ("text", "calls", "logs", "diff", "nouns")

#: Segments whose absence is normal. A conversation has no diff; a decision
#: has no logs.
OPTIONAL = ("calls", "logs", "diff")

#: The six kinds. Deliberately NOT a semantic topic: topic duplicates what
#: the dictionary already does and needs a labeller whose accuracy has never
#: been measured. Kind has few values, is near-deterministic to assign, and
#: is implied by how a question is phrased.
KINDS = ("decision", "measurement", "bug", "preference", "howto", "note")

#: Where a memory goes when its batch touched no file at all.
GENERAL = "_general"

_SEG_RE = re.compile(r"^---\s+(\w+)\s*$")
_HUNK = re.compile(r"^[+-](?![+-])")


# --------------------------------------------------------------- diff parsing

def changed_lines(diff_text):
    """The added and removed lines of a unified diff, without the markers.

    Context lines are NOT evidence that anything happened, so they are not
    indexed. Line numbers are not returned at all: they rot the moment the
    file is edited again, and a memory addressed by a line number decays
    silently. The content is what stays true.
    """
    out = []
    for ln in diff_text.splitlines():
        if ln.startswith("+++") or ln.startswith("---") or ln.startswith("@@"):
            continue
        if _HUNK.match(ln):
            out.append(ln[1:])
    return out


def changed_symbols(diff_text):
    """Tokens of the changed lines.

    One tokeniser covers code and markdown: `memweb.tokenize` emits the whole
    word and its pieces, and the piece split only fires on a seamed word. So
    `threads_for` yields threads/for/threads_for in a code hunk, and a prose
    hunk degrades to plain words with no special case.
    """
    toks = []
    for ln in changed_lines(diff_text):
        toks.extend(tokenize(ln))
    return set(toks)


def whole_identifiers(diff_text):
    """The identifiers of the changed lines, WITHOUT piece expansion."""
    out = set()
    for ln in changed_lines(diff_text):
        for m in memweb._WORD.finditer(ln):
            out.add(m.group(0).lower())
    return out


def cap_text(text, cap):
    """Cut a memory's text at `cap` tokens, on a LINE boundary.

    Cutting mid-line would leave a fragment that indexes as a real line. The
    tail is what goes: a memory written to the project's own rules names the
    thing and says what happened in its first sentence, so the front is the
    part that must survive. Returns (text, tokens_removed).
    """
    lines = text.splitlines()
    out, n = [], 0
    for ln in lines:
        k = len(tokenize(ln))
        if n + k > cap and out:
            break
        out.append(ln)
        n += k
    if len(out) == len(lines):
        return text, 0
    dropped = sum(len(tokenize(l)) for l in lines[len(out):])
    return "\n".join(out), dropped


def content_words(text, tags="", web=None):
    """The fallback noun list, when nothing supplied one.

    NOT a part-of-speech tagger. A tagger is per-language and hardcoding one
    ends multilingual support, which is a standing constraint. What is
    language-neutral is SHAPE and repetition: a word the memory uses more than
    once, or that carries a seam or real length, is what the memory is about.
    A model writing the memory should pass `nouns=` instead -- it can actually
    tell a noun from a verb, in any language, and this is only the floor.
    """
    #: A word the whole store already uses everywhere is not what THIS memory
    #: is about, whatever part of speech it is. That test is the corpus's own
    #: statistic, so it works in any language and needs no list.
    common = set()
    if web is not None and web.n_docs:
        cut = 0.20 * web.n_docs
        common = {t for t, d in web.df.items() if d > cut}
    seen = Counter()
    for w in tokenize(text):
        seen[w] += 1
    out = []
    for w, c in seen.most_common():
        if w in common:
            continue
        if len(w) >= 5 or "_" in w or c > 1:
            out.append(w)
        if len(out) >= 12:
            break
    for t in tags.split():
        lw = t.lower()
        if lw not in out:
            out.append(lw)
    return out


# ------------------------------------------------------------------ the model

class Batch:
    """One write event. The metadata container."""

    __slots__ = ("id", "prompt_id", "active_files", "diff", "path", "ts",
                 "linkers")

    def __init__(self, bid, prompt_id="", active_files=(), diff="", path="",
                 ts=0, linkers=()):
        self.id = bid
        self.prompt_id = prompt_id
        self.active_files = tuple(active_files)
        self.diff = diff
        #: the folder this batch's memories live under. Derived from
        #: active_files, never guessed from the text.
        self.path = path or folder_of(active_files)
        self.ts = ts
        self.linkers = list(linkers)

    @property
    def symbols(self):
        return changed_symbols(self.diff) if self.diff else set()

    def to_json(self):
        return {"id": self.id, "prompt_id": self.prompt_id,
                "active_files": list(self.active_files), "diff": self.diff,
                "path": self.path, "ts": self.ts, "linkers": self.linkers}


class Link:
    """A typed, directed, attributed edge.

    An id on its own says two records are related and nothing else. The type
    says how, the direction says which way, `by` says what wrote it -- which
    is the whole of the rule that a link is worth following in proportion to
    how much the retrieval that created it knew that the query-time scorer
    does not. A link written by the bare lexical scorer is a cache of the
    scorer's own opinion; one written by the bridge, by the model, or by the
    diff is information. `note` gives the edge its own searchable text, so a
    link can be admitted on relevance instead of followed blindly.
    """

    TYPES = ("supersedes", "superseded-by", "caused-by", "same-artifact",
             "follow-up", "contradicts")
    BY = ("bridge", "model", "diff", "explicit", "lexical")

    __slots__ = ("to", "type", "by", "note")

    def __init__(self, to, type="follow-up", by="explicit", note=""):
        self.to = to
        self.type = type
        self.by = by
        self.note = note

    def encode(self):
        return "%s:%s:%s" % (self.to, self.type, self.by)

    @staticmethod
    def decode(s):
        p = (s.split(":") + ["follow-up", "explicit"])[:3]
        return Link(p[0], p[1], p[2])


class Record:
    __slots__ = ("id", "batch", "kind", "tags", "path", "segments", "links",
                 "verbatim", "topics", "cut")

    def __init__(self, rid, segments, batch=None, kind="note", tags="",
                 path="", links=(), verbatim=False, topics=()):
        self.id = rid
        self.batch = batch
        self.kind = kind if kind in KINDS else "note"
        self.tags = tags
        self.path = path
        self.segments = dict(segments)
        self.links = list(links)
        #: the text segment is already exactly what should be indexed --
        #: a flat corpus file, header lines and all. Set for imported
        #: corpora so the regression indexes byte-identical text.
        self.verbatim = verbatim
        #: the class paths this memory is filed under. Persisted with the
        #: record: a store that reloads without its classes silently loses a
        #: whole channel, and nothing in the output says so.
        self.topics = list(topics)
        self.cut = 0

    @property
    def nouns(self):
        return self.segments.get("nouns", "").split()

    def has(self, seg):
        return bool(self.segments.get(seg, "").strip())

    def available(self):
        return [s for s in OPTIONAL if self.has(s)]


def folder_of(files):
    """The folder a batch's memories live under: the deepest common folder of
    the files it touched. A batch that touched nothing lands in GENERAL.

    Mirroring the project's own tree is not project-specific tuning -- the
    tree is read from whatever repository is loaded, and no name, path or
    extension appears in this file.
    """
    files = [f.replace("\\", "/") for f in files if f]
    if not files:
        return GENERAL
    parts = [f.rsplit("/", 1)[0] if "/" in f else "" for f in files]
    if not parts:
        return GENERAL
    common = parts[0].split("/")
    for p in parts[1:]:
        q = p.split("/")
        k = 0
        while k < min(len(common), len(q)) and common[k] == q[k]:
            k += 1
        common = common[:k]
    return "/".join(common) or GENERAL


def path_prox(a, b):
    """0..1 -- how much of two folder paths agree, from the root down."""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    x, y = a.split("/"), b.split("/")
    k = 0
    while k < min(len(x), len(y)) and x[k] == y[k]:
        k += 1
    return k / float(max(len(x), len(y)))



# ------------------------------------------------------------- the class tree

class Topic:
    """A TOPIC IS A CLASS, with a parent and children.

    Three things live on it, and each is there for a different reason:

      * `desc` -- a WRITTEN description of what belongs here, the kind a
        person would write. Never its children concatenated. That mistake is
        what made the first topic experiment meaningless: a topic document
        built by gluing its members together had 130 distinct tokens across
        the whole index and every sibling looked identical.
      * `members` -- the records classed here. Many-to-many on purpose: a real
        memory straddles topics, and a record reachable from either of two
        classes is the reason a class can be used at all.
      * `groups` -- the links INSIDE the topic, each pointing at a file or a
        batch of files. This is what makes the class more than a label: it
        says which artefacts the topic is about, independently of which
        memories happen to mention them.

    The chain of names is the PATH. It is carried on every shortlist row so a
    reader knows where a memory sits before opening it, and it is scored as a
    channel. It is never a gate and never a funnel: depth costs nothing in
    recall because there is only ever one admission step, and that step is a
    union.
    """

    __slots__ = ("name", "desc", "parent", "children", "members", "groups")

    def __init__(self, name, desc="", parent=None):
        self.name = name
        self.desc = desc
        self.parent = parent
        self.children = []
        self.members = set()
        #: [{"name": str, "files": [...], "batches": [...]}]
        self.groups = []

    @property
    def path(self):
        out, node = [], self
        while node is not None:
            out.append(node.name)
            node = node.parent
        return "/".join(reversed(out))

    def lineage(self):
        out, node = [], self
        while node is not None:
            out.append(node)
            node = node.parent
        return out

    def scoring_doc(self, decay=0.5):
        """Own description, plus ancestors' at a decayed weight.

        INHERITANCE, NOT GATING. The measured failure of the first design was
        a funnel -- topic then subtopic, each one able to lose the answer. A
        child that borrows its parents' vocabulary is scored in ONE pass with
        every other node, so the tree can be any depth and there is still only
        one place where anything can be lost.
        """
        lines, w = [], 1.0
        for node in self.lineage():
            if node.desc:
                lines.append((node.desc + " ") * max(1, int(round(w * 2))))
            w *= decay
        return "\n".join(lines)

    def add_group(self, name, files=(), batches=()):
        self.groups.append({"name": name, "files": list(files),
                            "batches": list(batches)})
        return self.groups[-1]


class TopicTree:
    """The class hierarchy, and the index over its descriptions."""

    def __init__(self):
        self.topics = {}
        self.of = defaultdict(set)      # record id -> {topic path}
        self.web = None
        self.scorer = None

    def ensure(self, path, desc=""):
        """Create a class and every ancestor it needs."""
        parts = [p for p in path.split("/") if p]
        node, cur = None, ""
        for name in parts:
            cur = (cur + "/" + name) if cur else name
            t = self.topics.get(cur)
            if t is None:
                t = Topic(name, "", node)
                self.topics[cur] = t
                if node is not None:
                    node.children.append(t)
            node = t
        if node is not None and desc:
            node.desc = desc
        return node

    def assign(self, rid, path):
        t = self.topics.get(path) or self.ensure(path)
        t.members.add(rid)
        self.of[rid].add(t.path)
        return t

    def paths_of(self, rid):
        return sorted(self.of.get(rid, ()))

    def build(self, ctx=1, pool_p=1.0):
        """Index the DESCRIPTIONS. Ten to a few hundred documents, so this is
        nearly free -- 1.2 ms measured on the earlier ten-topic run."""
        w = Web(window=6, min_ctx=2)
        for path, t in self.topics.items():
            doc = t.scoring_doc()
            if doc.strip():
                w.add(path, doc)
        w.finish()
        self.web = w
        self.scorer = Scorer(w, ctx=ctx, pool_p=pool_p)
        return self

    def rank(self, landed, keep=2):
        """Topic classes, best first. The caller unions their members in as a
        channel -- it must never use this to restrict anything."""
        if not self.web or not self.web.n_docs or not landed:
            return []
        return [(path, s) for s, path, _, _ in self.scorer.run(landed, keep=keep)]


# ------------------------------------------------------------- serialisation

def dump_record(rec):
    head = ["Kind: %s" % rec.kind, "Path: %s" % (rec.path or GENERAL)]
    if rec.topics:
        head.append("Topics: %s" % " ".join(rec.topics))
    if rec.batch:
        head.append("Batch: %s" % rec.batch)
    if rec.tags:
        head.append("Tags: %s" % rec.tags)
    if rec.links:
        #: PLAIN ids on `Links:`, so memweb's own parser sees exactly what it
        #: has always seen and the link channel is unchanged. The types live
        #: on their own line.
        head.append("Links: %s" % " ".join(l.to for l in rec.links))
        head.append("Linkers: %s" % " ".join(l.encode() for l in rec.links))
    body = []
    for s in SEGMENTS:
        v = rec.segments.get(s, "")
        if v and v.strip():
            body.append("--- %s\n%s" % (s, v.rstrip()))
    return "\n".join(head) + "\n\n" + "\n\n".join(body) + "\n"


def parse_record(rid, raw):
    kind, path, batch, tags, links, topics = "note", "", None, "", [], []
    segs, cur, buf = {}, "text", []
    for ln in raw.splitlines():
        m = _SEG_RE.match(ln)
        if m and m.group(1) in SEGMENTS:
            if buf:
                segs[cur] = "\n".join(buf).strip()
            cur, buf = m.group(1), []
            continue
        k, _, v = ln.partition(":")
        key = k.strip().strip("*#").lower()
        val = v.strip().strip("*").strip()
        if not segs and not buf:
            if key == "kind":
                kind = val
                continue
            if key == "path":
                path = val
                continue
            if key == "batch":
                batch = val
                continue
            if key == "topics":
                topics = val.split()
                continue
            if key == "tags":
                tags = val
                continue
            if key == "links":
                continue
            if key == "linkers":
                links = [Link.decode(x) for x in val.split() if x]
                continue
        buf.append(ln)
    if buf:
        segs[cur] = "\n".join(buf).strip()
    if not links and not segs.get("text"):
        segs["text"] = raw.strip()
    return Record(rid, segs, batch=batch, kind=kind, tags=tags, path=path,
                  links=links, topics=topics)


# ------------------------------------------------------------------ the store

class Store:
    """Records, batches, and one Web per segment.

    A store whose records have only a `text` segment, no batch and no typed
    links is EXACTLY flat memweb -- the extra webs are empty, the attribute
    boost is 1.0 for everything, and the folder channel is not built. That
    equivalence is the regression test.
    """

    def __init__(self, ctx=1, pool_p=0.5, window=6, min_ctx=2):
        self.records = {}
        self.batches = {}
        self.webs = {}
        self.scorers = {}
        self._built = False
        self._cfg = dict(ctx=ctx, pool_p=pool_p, window=window,
                         min_ctx=min_ctx)
        #: reverse indexes over batch metadata. These are ATTRIBUTES: they
        #: are matched, never scored.
        self.by_folder = defaultdict(set)
        self.by_file = defaultdict(set)
        self.by_symbol = defaultdict(set)
        #: the class hierarchy. Empty is legal: a store with no topics
        #: behaves exactly as one without the mechanism.
        self.topics = TopicTree()
        #: rid -> embedding, filled by `embed_all` at write time.
        self.vectors = {}

    # ------------------------------------------------------------- write path

    def add_batch(self, batch):
        #: a write event may carry SEVERAL memories, so a batch that already
        #: exists is reused rather than replaced.
        return self.batches.setdefault(batch.id, batch)

    def add(self, rec, topic=None):
        self.records[rec.id] = rec
        if topic:
            for path in ([topic] if isinstance(topic, str) else topic):
                self.topics.assign(rec.id, path)
                if path not in rec.topics:
                    rec.topics.append(path)
        b = self.batches.get(rec.batch)
        if not rec.path:
            rec.path = b.path if b else GENERAL
        self.by_folder[rec.path].add(rec.id)
        if b:
            for f in b.active_files:
                self.by_file[f.replace("\\", "/")].add(rec.id)
            for s in b.symbols:
                self.by_symbol[s].add(rec.id)
        self._built = False
        return rec

    def build(self):
        """One Web per segment. Records missing a segment are simply absent
        from that web, so an empty segment costs nothing at query time."""
        cfg = self._cfg
        order = list(self.records)
        for seg in SEGMENTS:
            w = Web(window=cfg["window"], min_ctx=cfg["min_ctx"])
            for rid in order:
                rec = self.records[rid]
                body = rec.segments.get(seg, "")
                if (seg == "text" and not rec.verbatim
                        and "Tags:" not in body):
                    #: the tags and the typed-link notes belong to the text
                    #: space: they are prose written for retrieval. A
                    #: verbatim record already carries them in its body.
                    extra = [l.note for l in rec.links if l.note]
                    body = "\n".join(
                        x for x in ([("Tags: " + rec.tags) if rec.tags else "",
                                     body] + extra) if x)
                    if rec.links:
                        body += "\nLinks: " + " ".join(l.to for l in rec.links)
                if not body.strip():
                    continue
                #: THE ADDRESS goes in with the memory, so every posting the
                #: dictionary makes for this segment resolves to a place on
                #: disk and to the write event that produced it.
                w.add(rid, body,
                      batch=self.batches.get(rec.batch),
                      addr=memweb.Address(rec.path, rec.batch or "", rid, seg))
            w.finish()
            self.webs[seg] = w
            self.scorers[seg] = Scorer(w, ctx=cfg["ctx"],
                                       pool_p=cfg["pool_p"])
        #: pool_p=1.0 -- MEAN, not sum. Class documents are written prose of
        #: uneven length, and with a sum a class wins by having a longer
        #: description rather than a better one. That is what made two classes
        #: swallow 39% of the corpus.
        self.topics.build(ctx=cfg["ctx"], pool_p=1.0)
        self._built = True
        return self


    # ----------------------------------------------------------- write path

    #: assigns a topic CLASS to a new memory. Signature:
    #:     labeller(text, tags, existing_paths) -> "a/b/c"
    #: It is shown the existing class list on purpose -- that is what stops
    #: the tree drifting into hundreds of near-duplicate classes -- and it
    #: sees the memory's own text and nothing else. It never sees a query.
    topic_labeller = None

    #: THE TEXT CAP, in tokens. Applies to the text segment only -- calls and
    #: logs are separate segments, are never scored against the text channel,
    #: and are pulled on demand, so capping them would only lose detail
    #: without protecting anything.
    #:
    #: WHY A CAP EXISTS AT ALL: a record pools as sum / count^pool_p, so with
    #: pool_p below 1.0 a long record's score rises with its length for no
    #: better reason than being long. Measured on a corpus of ~30-word
    #: records: at 400 words one memory intrudes into the top ten of 7 of 30
    #: unrelated queries, at 1600 words all 30, at 3200 it takes rank 1 on 25.
    #: The cap is the blunt half of the fix; `pool_p=1.0` is the other half
    #: and is what makes a cap this generous safe.
    CAP_TOKENS = 1500

    def write(self, rid, text, calls="", logs="", diff="", tags="", kind="note",
              active_files=(), prompt_id="", ts=0, topic=None, nouns=None,
              bridge=(), link_per=0, batch_id=None, cap_tokens=None):
        """ONE memory, all the way in. This is the whole write path.

          1. the BATCH first -- the folder is derived from the files it
             touched, and everything else is addressed under that.
          2. the memory is tokenised into its OWN dictionary, per segment.
             Nothing has touched the main dictionary yet, so this is the only
             moment the new memory can be compared with the store.
          3. NOVELTY is read off that comparison. Diagnostic only.
          4. the TOPIC CLASS is chosen from the existing list, or proposed.
          5. LINKS are written by running retrieval for the new memory against
             what is already stored, WITH THE BRIDGE IN IT. A link written by
             the bare lexical scorer is a cache of the scorer's own opinion
             and measured as adding nothing.
          6. the temp dictionaries are MERGED into the main ones.

        `seal()` must run before querying: `finish()` is a whole-corpus
        statistic and cannot be maintained per write.
        """
        if topic is None and self.topic_labeller is not None:
            topic = self.topic_labeller(text, tags, sorted(self.topics.topics))
        first_topic = (topic if isinstance(topic, str)
                       else (topic[0] if topic else None))
        #: WHERE A MEMORY IS STORED. Mirroring the project's folders is the
        #: rule when the write event touched files. A memory that touched none
        #: -- a decision, a conversation, anything not about code -- would all
        #: pile into one folder, which is the thing this is meant to stop, so
        #: it falls back to the CLASS PATH. Same principle either way: the
        #: folder is a real division of the store, not a label on a heap.
        #: THE BATCH'S folder mirrors the project; it is a property of the
        #: write event. THE RECORD'S folder is the batch's when files were
        #: touched, and otherwise its OWN class -- one write event can produce
        #: memories about different things, and filing them together because
        #: they arrived together would undo the split.
        b = self.batches.get(batch_id) if batch_id else None
        if b is None:
            b = Batch(batch_id or ("b" + str(rid)), prompt_id=prompt_id,
                      active_files=active_files, diff=diff, ts=ts,
                      path=folder_of(active_files) if active_files else "")
            self.add_batch(b)
        rec_path = b.path if active_files else (first_topic or GENERAL)
        cap = self.CAP_TOKENS if cap_tokens is None else cap_tokens
        text, cut = cap_text(text, cap) if cap else (text, 0)

        #: THE NOUNS. Written as their own token space, `noun-<word>`, so a
        #: question's own content words can be matched against what a memory
        #: is ABOUT rather than against everything it happens to contain.
        #: They are supplied by whatever wrote the memory; `content_words` is
        #: only the fallback when nothing did.
        nn = (list(nouns) if nouns
              else content_words(text, tags, self.webs.get("text")))
        segs = {"text": text, "calls": calls, "logs": logs, "diff": diff,
                "nouns": " ".join(nn)}
        segs = {k: v for k, v in segs.items() if v and v.strip()}
        rec = Record(rid, segs, batch=b.id, kind=kind, tags=tags,
                     path=rec_path)
        rec.cut = cut

        temps = {}
        for seg, body in segs.items():
            body_ix = body
            #: the tags belong in the text token space, but a record whose
            #: body already carries its own `Tags:` line must not have them
            #: counted twice -- that doubles their idf contribution and is
            #: invisible in every output.
            if seg == "text" and tags and "Tags:" not in body:
                body_ix = "Tags: " + tags + "\n" + body
            t = memweb.TempDict(rid, batch=b,
                                addr=memweb.Address(rec_path, b.id, rid, seg))
            temps[seg] = t.take(body_ix, self._cfg["window"])

        wt = self.webs.get("text")
        novelty = wt.novelty(temps["text"]) if (wt and "text" in temps) else 1.0

        if link_per and wt is not None and wt.n_docs:
            for other in self._link_targets(temps["text"], bridge, link_per):
                by = "bridge" if bridge else "lexical"
                rec.links.append(Link(other, "follow-up", by, tags))
                self.records[other].links.append(
                    Link(rid, "follow-up", by, self.records[other].tags))
                #: THE WRITE EVENT RECORDS WHAT IT LINKED. The spec puts
                #: `linkers` alongside `active_files` and `prompt_id` as
                #: detail reachable from any word of this memory, so it has to
                #: live on the batch, not only on the record.
                edge = "%s->%s" % (rid, other)
                if edge not in b.linkers:
                    b.linkers.append(edge)

        self.records[rid] = rec
        self.by_folder[rec.path].add(rid)
        for f in b.active_files:
            self.by_file[f.replace("\\", "/")].add(rid)
        for sym in b.symbols:
            self.by_symbol[sym].add(rid)
        if topic:
            for path in ([topic] if isinstance(topic, str) else topic):
                self.topics.assign(rid, path)
                if path not in rec.topics:
                    rec.topics.append(path)

        for seg, t in temps.items():
            w = self.webs.get(seg)
            if w is None:
                w = self.webs[seg] = Web(window=self._cfg["window"],
                                         min_ctx=self._cfg["min_ctx"])
            w.merge(t)
        self._built = False
        return rec, novelty

    #: how many tokens the cap removed, summed over the store. Zero on a
    #: corpus of short memories; the number to watch on a real one.
    def cut_total(self):
        return sum(getattr(r, "cut", 0) for r in self.records.values())

    def _link_targets(self, temp, bridge, per):
        w = self.webs["text"]
        landed = {t: 1.0 for t in temp.toks if t in w.df}
        for term in bridge:
            for t in tokenize(term):
                if t in w.df:
                    landed[t] = 1.0
        if not landed:
            return []
        sc = self.scorers.get("text") or Scorer(w, ctx=self._cfg["ctx"],
                                                pool_p=self._cfg["pool_p"])
        return [d for _, d, _, _ in sc.run(landed, keep=per)]

    def seal(self):
        """Close the whole-corpus statistics. Cheap per batch, far too
        expensive per memory."""
        for seg, w in self.webs.items():
            w.finish()
            self.scorers[seg] = Scorer(w, ctx=self._cfg["ctx"],
                                       pool_p=self._cfg["pool_p"])
        self.link_topic_groups()
        self.topics.build(ctx=self._cfg["ctx"], pool_p=1.0)
        self._built = True
        return self

    def link_topic_groups(self):
        """THE LINKS INSIDE A TOPIC. Each group names the files and the write
        events the class's own memories touched, so a class says which
        artefacts it is about without anyone reading its members."""
        for path, t in self.topics.topics.items():
            files, batches = set(), set()
            for rid in t.members:
                rec = self.records.get(rid)
                b = self.batches.get(rec.batch) if rec else None
                if b:
                    files.update(b.active_files)
                    batches.add(b.id)
            t.groups = []
            if files or batches:
                t.add_group("touched", sorted(files), sorted(batches))
        return self

    # ------------------------------------------------- write-time diagnostics

    def confusability(self, rec):
        """How much of this record's rare vocabulary the store already holds.

        1.0 means it is indistinguishable from what is there; 0.0 means it is
        entirely new. This is a DIAGNOSTIC, not a filter -- nothing is
        rejected, nothing is merged automatically. It exists because the
        measured write-path win came from competing records becoming less
        confusable, and that was achieved blind; this makes it a number.
        """
        w = self.webs.get("text")
        if not w or not w.n_docs:
            return 0.0
        toks = set(tokenize(rec.segments.get("text", "")))
        rare = [t for t in toks if 0 < w.df.get(t, 0) <= 0.10 * w.n_docs]
        novel = [t for t in toks if t not in w.df]
        d = len(rare) + len(novel)
        return (len(rare) / float(d)) if d else 1.0

    def derive_supersedes(self, rec, min_overlap=1, rare_frac=0.05):
        """Candidate supersessions, from the diff.

        If an earlier batch changed symbols this batch also changed, the
        earlier memory MAY be stale. It is a proposal for the write path to
        confirm, never an automatic edge: a later edit to the same symbol is
        often unrelated to the earlier claim. Returned, not applied.
        """
        b = self.batches.get(rec.batch)
        if not b or not b.diff:
            return []
        #: RARE SYMBOLS ONLY. Every changed line carries boilerplate -- the
        #: call's own arguments, the file path, the language's keywords -- and
        #: two records that touched the same file share dozens of those. An
        #: overlap counted over all tokens therefore fires on almost every
        #: pair and finds nothing. What identifies a change is the token the
        #: rest of the corpus does not have, so the overlap is counted over
        #: the diff dictionary's rare half only. The cut is a fraction of a
        #: corpus statistic, never a list of words.
        #: WHOLE identifiers, not their pieces. `backoff_segment` splitting
        #: into backoff/segment matches every other symbol built from either
        #: half, and that dilution is most of the false edges. Measured:
        #: whole words 16/20 recall at 7.3% precision, pieces 12/20 at 3.2%.
        #: Both are too noisy to ship -- see the note on this method.
        wd = self.webs.get("diff")
        mine = whole_identifiers(b.diff)
        if wd is not None and wd.n_docs:
            cut = max(1.0, rare_frac * wd.n_docs)
            mine = {t for t in mine if 0 < wd.df.get(t, 0) <= cut}
        if not mine:
            return []
        hits = Counter()
        for s in mine:
            for other in self.by_symbol.get(s, ()):
                if other != rec.id:
                    hits[other] += 1
        out = []
        for other, n in hits.most_common():
            if n < min_overlap:
                break
            ob = self.batches.get(self.records[other].batch)
            if ob and b.ts and ob.ts and ob.ts < b.ts:
                out.append((other, n))
        return out

    # -------------------------------------------------------------- retrieval

    def channels(self, question, bridge_terms=(), only=None):
        """The query views. Returns [(segment, {token: closeness}, label)].

        Exactly memweb's discipline: each view is independent and the pools
        are unioned later. The diff view is the new one, and it is a view of
        the same query against a different token space -- not a re-weighting
        of the text view.
        """
        wt = self.webs["text"]
        qt = tokenize(question)
        L = {t: 1.0 for t in qt if t in wt.df}
        B = {}
        for term in bridge_terms:
            for t in tokenize(term):
                if t in wt.df and t not in L:
                    B[t] = 1.0
        out = [("text", L, "query"), ("text", B, "bridge")]
        #: THE NOUN CHANNEL. The same question, asked against what memories
        #: say they are ABOUT instead of everything they happen to contain.
        wn = self.webs.get("nouns")
        if wn is not None and wn.n_docs:
            N = {t: 1.0 for t in list(L) + list(B) if t in wn.df}
            if N:
                out.append(("nouns", N, "noun"))
        wd = self.webs.get("diff")
        if wd is not None and wd.n_docs:
            D = {}
            for t in list(L) + list(B):
                if t in wd.df:
                    D[t] = 1.0
            out.append(("diff", D, "diff"))
        wc = self.webs.get("calls")
        if wc is not None and wc.n_docs:
            C = {t: 1.0 for t in list(L) + list(B) if t in wc.df}
            out.append(("calls", C, "calls"))
        return [(s, ch, lab) for s, ch, lab in out
                if ch and (only is None or lab in only)]

    def _attr_boost(self, rid, active_files=(), qsyms=(), attr_w=0.0):
        """1.0 when there is no attribute evidence. Never below 1.0.

        The fields are combined by MAX because they all hang off one batch --
        one write event observed several ways, not several witnesses. attr_w
        defaults to 0, which makes this exactly 1.0 and the whole mechanism
        inert; the magnitude is unmeasured.
        """
        if attr_w <= 0:
            return 1.0
        rec = self.records[rid]
        b = self.batches.get(rec.batch)
        best = 0.0
        if b and active_files:
            af = {f.replace("\\", "/") for f in active_files}
            if af:
                mine = set(b.active_files)
                if mine:
                    best = max(best, len(af & mine) / float(len(af)))
                best = max(best, path_prox(rec.path, folder_of(active_files)))
        if b and qsyms:
            syms = b.symbols
            if syms:
                best = max(best, len(set(qsyms) & syms) / float(len(qsyms)))
        return 1.0 + attr_w * best

    def retrieve(self, question, bridge_terms=(), require=(), fts_db=None,
                 active_files=(), keep=30, attr_w=0.0, folder_channel=True,
                 follow=None, only=None, topic_channel=True, topic_keep=2,
                 want_segments=None):
        """The pool, as rows. Union of channels, links appended, nothing cut.

        Returns [(rid, row_dict)] where row_dict carries what the reader is
        shown: path, kind, tags, which segments exist, and whether anything
        claims to supersede this record.
        """
        if not self._built:
            self.build()
        #: THE PRE-CALL. Asked once, before any body is sent, whether this
        #: question needs the tool calls or the logs. When it is not wired,
        #: every existing segment is advertised on the row and the reader
        #: pulls what it wants -- which is why this defaults to unwired.
        if want_segments is None:
            want_segments = self.decide_segments(question)
        chans = self.channels(question, bridge_terms, only=only)
        qsyms = set()
        wd = self.webs.get("diff")
        if wd is not None:
            for _, ch, lab in chans:
                if lab == "diff":
                    qsyms = set(ch)

        #: the class and folder channels rank WITHIN a subset of the same
        #: scored order, so they must not pay for a second scoring pass. The
        #: first channel's ranking is computed once and shared.
        _cache = {}

        def _wide(i):
            if i not in _cache:
                seg_i, ch_i, _ = chans[i]
                _cache[i] = self.scorers[seg_i].run(
                    ch_i, keep=max(keep, keep * 20 if keep < 1000 else keep))
            return _cache[i]

        pools = []
        for seg, ch, lab in chans:
            p = self.scorers[seg].run(ch, keep=keep)
            if attr_w > 0:
                p = sorted(
                    ((s * self._attr_boost(d, active_files, qsyms, attr_w),
                      d, c, li) for s, d, c, li in p),
                    key=lambda x: -x[0])
            pools.append(p)

        #: THE FOLDER CHANNEL. Not a restriction -- a separate view that ranks
        #: only within the folders in play, unioned with the global pools. The
        #: global channels still hold every record, so a wrong folder cannot
        #: lose anything. Untested: this applies a discipline measured on
        #: channels to a signal never measured in this system.
        if folder_channel and active_files:
            tgt = folder_of(active_files)
            local = self.by_folder.get(tgt, set())
            if local:
                pools.append([x for x in _wide(0) if x[1] in local][:keep])

        #: THE TOPIC CHANNEL. The classes are scored, the best two are taken,
        #: and their MEMBERS enter as one more pool. Union, so a wrong class
        #: cannot lose anything -- which is what lets the tree be any depth.
        #: The earlier design gated here and lost half the answers at the
        #: second level; there is only one admission step now and it adds.
        if topic_channel and self.topics.topics:
            seg, ch, _ = chans[0]
            best = self.topics.rank(ch, keep=topic_keep)
            if best:
                mem = set()
                for path, _ in best:
                    t = self.topics.topics.get(path)
                    if t:
                        mem |= t.members
                        for kid in t.children:
                            mem |= kid.members
                if mem:
                    pools.append([x for x in _wide(0) if x[1] in mem][:keep])

        #: links, exactly as memweb appends them: no score of their own, so
        #: they can add and never displace.
        wt = self.webs["text"]
        if follow is None:
            follow = max((len(v) for v in wt.links.values()), default=0)
        linked = []
        if follow and pools:
            have = {d for p in pools for _, d, _, _ in p}
            for p in pools:
                for s_, d, _, _ in p:
                    rec = self.records.get(d)
                    for l in (rec.links[:follow] if rec else ()):
                        if l.to not in have and l.to in self.records:
                            have.add(l.to)
                            linked.append((s_, l.to))

        seen, out = set(), []
        for i in range(keep):
            for p in pools:
                if i < len(p) and p[i][1] not in seen:
                    seen.add(p[i][1])
                    out.append((p[i][1], p[i][0]))
        for s_, d in linked:
            if d not in seen:
                seen.add(d)
                out.append((d, s_))

        if require and fts_db is not None:
            import fts as _fts
            c = Counter()
            for g in require:
                for rid in (_fts.survivors(fts_db, [g]) or set()):
                    c[rid] += 1
            #: ALL-BUT-ONE. Never strict AND.
            ok = {rid for rid, n in c.items() if n >= len(require) - 1}
            if ok:
                out = [x for x in out if x[0] in ok]

        rows = []
        for rid, s in out:
            rec = self.records[rid]
            stale = any(l.type == "superseded-by" for l in rec.links)
            avail = rec.available()
            rows.append((rid, {
                "score": round(s, 4),
                "path": rec.path,
                "topic": "|".join(self.topics.paths_of(rid)),
                "kind": rec.kind,
                "tags": rec.tags,
                "segments": ([x for x in avail if x in want_segments]
                             if want_segments is not None else avail),
                "address": str(memweb.Address(rec.path, rec.batch or "", rid)),
                "stale": stale,
            }))
        return rows

    #: THE PRE-CALL, as specified: one cheap model call is asked whether the
    #: question needs tool calls or logs before any body is sent. It is a
    #: hook, not a hardcoded prompt -- pass any callable taking the question
    #: and returning a subset of OPTIONAL.
    #:
    #: It is OFF by default and the reason is worth keeping next to it: the
    #: reader can already see which segments exist on every row and pull what
    #: it wants, so the pre-call only saves a round trip when it guesses right
    #: and costs one when it guesses wrong. Its accuracy has never been
    #: measured. Wire it, measure it, then decide.
    segment_precall = None

    def decide_segments(self, question):
        if self.segment_precall is None:
            return None
        try:
            want = self.segment_precall(question)
        except Exception:
            return None
        return [s for s in OPTIONAL if s in (want or ())]

    def payload(self, rows, limit=None):
        """What the model actually reads. Segment availability is printed so
        the reader can decide to pull -- which is why there is no cheap
        pre-call asking whether tools or logs are needed."""
        out = []
        for rid, r in rows[:limit]:
            bits = [rid, r["topic"] or r["path"], r["kind"], r["tags"]]
            if r["segments"]:
                bits.append("+" + " +".join(r["segments"]))
            if r["stale"]:
                bits.append("~superseded")
            out.append(" | ".join(x for x in bits if x))
        return "\n".join(out)

    @staticmethod
    def precall_reference(question):
        """A reference pre-call, for wiring and for measuring against.

        The real one is a cheap model call -- `segment_precall` takes any
        callable. This one exists so the plumbing can be exercised and so a
        model implementation has something to beat. It is NOT a default.
        """
        q = question.lower()
        want = []
        if any(w in q for w in ("command", "ran", "run", "tool", "called",
                                "script", "argument")):
            want.append("calls")
        if any(w in q for w in ("error", "traceback", "failed", "output",
                                "log", "stack")):
            want.append("logs")
        if any(w in q for w in ("change", "changed", "diff", "patch", "edit",
                                "fix", "line")):
            want.append("diff")
        return want

    # ------------------------------------------------- the rerank stage

    #: A SECOND STAGE OVER THE POOL. Retrieval's job is admission: it gets
    #: every answer inside a pool of a few dozen out of ten thousand. Ranking
    #: inside that pool is a different problem and a small encoder is good at
    #: it -- but only if it is a REORDER. It sees the pool, it never chooses
    #: what the pool contains, so a bad rerank costs positions and can never
    #: lose an answer. Same law as everything else here.
    #:
    #: Signature: encoder(list_of_strings) -> list of vectors. A BI-encoder
    #: (all-MiniLM-L6-v2 is one) means memories are embedded ONCE at write
    #: time and the query alone is encoded per question, so the query-time
    #: cost is a few dozen dot products, not a few dozen forward passes.
    encoder = None

    #: all-MiniLM-L6-v2 truncates at 256 WORD PIECES by default and was
    #: trained at 128. Word pieces run ahead of words, so the usable budget is
    #: roughly 190 words -- anything past it is dropped by the encoder in
    #: silence, which is the worst way to lose text.
    EMBED_WORDS = 190

    def embed_payload(self, rid, max_words=None):
        """What the encoder is actually given for a memory.

        NOT the raw text. The nouns and tags are what the memory says it is
        about and they are already the highest-precision signal in the store,
        so they lead; the text follows and is cut to fit the encoder's window
        rather than being handed over to be truncated invisibly.
        """
        rec = self.records[rid]
        mw = self.EMBED_WORDS if max_words is None else max_words
        head = " ".join(x for x in (rec.tags, " ".join(rec.nouns)) if x)
        body = rec.segments.get("text", "")
        words = (head + " " + body).split()
        return " ".join(words[:mw])

    def embed_all(self, batch=256):
        """Embed every memory once. Write-time work, not query-time."""
        if self.encoder is None:
            raise RuntimeError("no encoder wired")
        ids = list(self.records)
        self.vectors = {}
        for i in range(0, len(ids), batch):
            chunk = ids[i:i + batch]
            for rid, v in zip(chunk,
                              self.encoder([self.embed_payload(r)
                                            for r in chunk])):
                self.vectors[rid] = v
        return len(self.vectors)

    #: HOW MANY ROWS THE RERANKER MAY TOUCH. This is not a detail -- it is
    #: the whole difference between reranking and re-retrieving.
    #:
    #: Retrieval's guarantee is a POOL: every answer inside the first N rows.
    #: A reranker let loose on the entire scored list can promote a record
    #: from position 900 to position 5, which is not reordering a pool, it is
    #: replacing the ranking that carries the guarantee. Measured, and badly:
    #: unwindowed, the vague pool for 100% presence went 41 -> 332 and top-5
    #: went 12/20 -> 3/20. Windowed to the operating point, the pool cannot
    #: get worse than the window by construction.
    RERANK_WINDOW = 50

    def rerank(self, question, rows, window=None, keep=None):
        """Reorder the FIRST `window` rows. Everything after them is left
        exactly where retrieval put it, and nothing is ever dropped."""
        if self.encoder is None or not getattr(self, "vectors", None):
            return rows
        w = self.RERANK_WINDOW if window is None else window
        head, tail = rows[:w], rows[w:]
        q = self.encoder([question])[0]
        have = [(rid, r) for rid, r in head if rid in self.vectors]
        miss = [(rid, r) for rid, r in head if rid not in self.vectors]

        def dot(a, b):
            return sum(x * y for x, y in zip(a, b))

        have.sort(key=lambda x: -dot(q, self.vectors[x[0]]))
        out = have + miss + tail
        return out[:keep] if keep else out

    def sub_memory_retrieval(self, rid, segment):
        """The reader's pull. The only way calls/logs/diff leave the store."""
        rec = self.records.get(rid)
        if not rec:
            return ""
        return rec.segments.get(segment, "")

    # ------------------------------------------------------------------- disk

    def save(self, root):
        """Write the store out, and REMOVE what is no longer in it.

        A save that only writes leaves the previous build's records on disk,
        and the next `load` reads them back as if they were real: deleted
        memories return, a rebuilt corpus is silently mixed with the old one,
        and every count is wrong in a way nothing in the output reveals. Found
        exactly that way -- a reload reported 10,000 batches for a store that
        held 3,848.
        """
        if os.path.isdir(root):
            want_rec = {(os.path.join(root, *(r.path or GENERAL).split("/")),
                         r.id + ".md") for r in self.records.values()}
            want_bat = {b.id + ".json" for b in self.batches.values()}
            for dirpath, _, names in os.walk(root):
                is_b = os.path.basename(dirpath) == "_batches"
                for n in names:
                    if is_b:
                        if n.endswith(".json") and n not in want_bat:
                            os.remove(os.path.join(dirpath, n))
                    elif n.endswith(".md") and (dirpath, n) not in want_rec:
                        os.remove(os.path.join(dirpath, n))
            #: and the folders those files were the only reason to have
            for dirpath, _, _ in sorted(os.walk(root), reverse=True):
                if (dirpath != root
                        and os.path.basename(dirpath) != "_batches"
                        and not os.listdir(dirpath)):
                    os.rmdir(dirpath)
        os.makedirs(os.path.join(root, "_batches"), exist_ok=True)
        with open(os.path.join(root, "_topics.json"), "w",
                  encoding="utf-8") as fh:
            json.dump({p: t.desc for p, t in self.topics.topics.items()}, fh)
        if getattr(self, "vectors", None):
            with open(os.path.join(root, "_vectors.json"), "w",
                      encoding="utf-8") as fh:
                json.dump({k: list(map(float, v))
                           for k, v in self.vectors.items()}, fh)
        for b in self.batches.values():
            with open(os.path.join(root, "_batches", b.id + ".json"), "w",
                      encoding="utf-8") as fh:
                json.dump(b.to_json(), fh)
        for rec in self.records.values():
            #: folders are created lazily, as they accrue memories. A project
            #: with 1450 files does not get 1450 empty directories.
            d = os.path.join(root, *(rec.path or GENERAL).split("/"))
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, rec.id + ".md"), "w",
                      encoding="utf-8") as fh:
                fh.write(dump_record(rec))
        return root

    @classmethod
    def load(cls, root, **kw):
        st = cls(**kw)
        tp = os.path.join(root, "_topics.json")
        if os.path.exists(tp):
            for path, desc in json.load(open(tp, encoding="utf-8")).items():
                st.topics.ensure(path, desc)
        vp = os.path.join(root, "_vectors.json")
        if os.path.exists(vp):
            st.vectors = json.load(open(vp, encoding="utf-8"))
        bdir = os.path.join(root, "_batches")
        if os.path.isdir(bdir):
            for n in sorted(os.listdir(bdir)):
                d = json.load(open(os.path.join(bdir, n), encoding="utf-8"))
                st.add_batch(Batch(d["id"], d.get("prompt_id", ""),
                                   d.get("active_files", ()), d.get("diff", ""),
                                   d.get("path", ""), d.get("ts", 0),
                                   d.get("linkers", ())))
        for dirpath, _, names in os.walk(root):
            if os.path.basename(dirpath) == "_batches":
                continue
            for n in sorted(names):
                if not n.endswith(".md"):
                    continue
                p = os.path.join(dirpath, n)
                rid = os.path.splitext(n)[0]
                raw = open(p, encoding="utf-8", errors="replace").read()
                rec = parse_record(rid, raw)
                st.add(rec, topic=rec.topics or None)
        return st.build()


def from_flat_dir(path, **kw):
    """A flat memweb corpus loaded as a Store: one text segment, no batch, no
    typed links. This is the path the regression uses."""
    st = Store(**kw)
    for name in sorted(os.listdir(path)):
        p = os.path.join(path, name)
        if not os.path.isfile(p):
            continue
        rid = os.path.splitext(name)[0]
        raw = open(p, encoding="utf-8", errors="replace").read()
        tags = ""
        links = []
        for ln in raw.splitlines():
            k, _, v = ln.partition(":")
            key = k.strip().strip("*#").lower()
            if key == "tags" and not tags:
                tags = v.strip().strip("*").strip()
            elif key == "links" and not links:
                links = [Link(x, "follow-up", "explicit")
                         for x in v.replace(",", " ").split() if x]
        st.add(Record(rid, {"text": raw}, kind="note", tags=tags,
                      path=GENERAL, links=links, verbatim=True))
    return st.build()
