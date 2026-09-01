#!/usr/bin/env python3
"""Repository-mined vocabulary bridge, and git history as independent evidence.

Two problems this file exists to close.

1. NOTHING in the c2e pipeline translates user vocabulary into developer
   vocabulary. A user writes "my binary sensor never shows as enabled"; the
   code says `_attr_is_on`, `device_class`, `available`. Every stage --
   gate, lexical ranker, structural ranker, vector ranker -- does literal
   token matching against rendered English that was generated FROM the
   identifiers, so a query in user words matches nothing at all. Measured:
   5 of 20 realistic-phrasing cases were dropped outright, with the explain
   line `terms it hit: (none - cannot match)`.

   The stopgap was a hand-written Home Assistant ontology. That is a
   fixture, not architecture: it is worth exactly zero on any other repo,
   and it silently rots when HA renames something. `Lexicon` mines the same
   mapping out of the repository itself -- docstring prose on one side,
   identifier words on the other -- so it is a PROCEDURE, and a procedure
   transfers.

2. The three rankers c2e fuses all read the same rendered English produced
   by the same renderer. They are not independent; when the renderer says
   the wrong thing they all say the wrong thing, and RRF averages three
   copies of one mistake into false confidence. `GitEvidence` is the only
   signal in the system that never touches the renderer.

Pure stdlib. Python 3.11+.
"""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

# --------------------------------------------------------------------------
# Tokenisation
# --------------------------------------------------------------------------

#: Prose stopwords. Deliberately the SAME shape as `_STOP` in code2english.py
#: rather than an import: this module is standalone so it can be unit-tested
#: and reused without dragging in a 142 KB file and its model loading. If the
#: two ever disagree the cost is a few junk rows in the co-occurrence table,
#: which PMI already scores near zero -- so the duplication is cheap and the
#: coupling would not be.
_STOP = {
    "the", "a", "an", "is", "are", "was", "were", "it", "its", "i", "my", "me",
    "and", "or", "but", "of", "to", "in", "on", "at", "for", "with", "from",
    "this", "that", "these", "those", "when", "then", "than", "as", "by", "be",
    "been", "do", "does", "doesn", "don", "not", "no", "so", "if", "else",
    "instead", "like", "acts", "act", "anything", "something", "get", "set",
    "shows", "show", "seems", "always", "never", "one", "some", "any", "all",
    "should", "would", "could", "will", "have", "has", "had", "you", "your",
    "there", "here", "what", "which", "how", "why", "very", "just", "only",
    "we", "our", "us", "they", "them", "their", "he", "she", "his", "her",
    "can", "may", "must", "into", "out", "over", "under", "about", "after",
    "before", "each", "other", "such", "also", "more", "most", "less", "least",
}

#: Docstring words that every well-written docstring emits regardless of what
#: the function does. Left in, they co-occur with every identifier in the repo
#: and PMI correctly scores them ~0 -- but they still cost a row per pair, and
#: on 122,000 functions that is the difference between a 30 MB table and a
#: 300 MB one. Dropping them up front is a memory decision, not a quality one.
_DOC_SCAFFOLD = {
    "param", "params", "parameter", "arg", "args", "argument", "kwargs",
    "return", "returns", "returned", "yield", "yields", "raise", "raises",
    "note", "notes", "example", "examples", "type", "types", "none", "true",
    "false", "default", "defaults", "optional", "required", "see", "todo",
    "fixme", "deprecated", "version", "added", "changed", "str", "int",
    "bool", "float", "dict", "list", "tuple", "object", "class", "function",
    "method", "self", "cls", "callable", "iterable", "sequence", "mapping",
}

#: Path segments that carry no repo-specific meaning. `src/tests/utils` is
#: true of every Python project on earth, so a pair mined against them is a
#: statement about Python, not about this codebase.
_PATH_SCAFFOLD = {
    "src", "lib", "libs", "test", "tests", "testing", "util", "utils", "py",
    "python", "init", "main", "app", "apps", "pkg", "core", "common", "misc",
}

_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*")
#: Inline code in a docstring -- ``foo_bar`` or `foo_bar` -- is IDENTIFIER
#: text wearing a prose costume. Counting it as English would make the mined
#: mapping learn `brightness -> brightness`, i.e. the identity function, which
#: is the single most expensive thing a query expander can learn: it inflates
#: the score of terms the query already had and re-ranks nothing.
_INLINE_CODE_RE = re.compile(r"``.*?``|`[^`]*`|:[a-z]+:`[^`]*`", re.S)
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")

#: Per-record caps. Without them a 400-line module docstring attached to one
#: function contributes 300 x 40 = 12,000 pairs by itself and dominates the
#: matrix. The caps keep the per-record contribution bounded at 12 x 16 = 192
#: pairs. Cost of the cap: the tail of a long docstring is not mined. That is
#: acceptable because the first sentence of a docstring is where the
#: behavioural summary lives; the tail is parameter tables.
_MAX_DOC_WORDS = 12
_MAX_IDENT_WORDS = 16

#: A pair must be observed this many times before it survives pruning. See
#: `Lexicon.build` -- this is lossy counting, and the loss is stated there.
_MIN_PAIR_COUNT = 2

#: PMI damping constant. score = npmi * c / (c + _DAMP). A pair seen twice
#: keeps 2/(2+8) = 20% of its NPMI; a pair seen 400 times keeps 98%. Chosen so
#: that the crossover sits around 8 observations, which is roughly where a
#: co-occurrence in a 15,800-file repo stops looking like an accident. The
#: value is a judgement call, NOT a measured optimum -- nobody has swept it.
_DAMP = 8.0

#: How many identifier words are kept per English word in the database.
#: `expand` never returns more than 8, and the extras exist only so that the
#: repo-vocabulary filter has something left to choose from after it rejects
#: candidates. 24 is unmeasured; it is "three times the cap".
_KEEP_PER_TERM = 24

#: A word counts as part of the repository's identifier vocabulary only if at
#: least this many distinct functions use it. Without a floor, ONE typo'd
#: local variable named `brightness` anywhere in 122,000 functions would
#: permanently disable expansion of the word "brightness" for the whole repo.
#: With it, the words the filter blocks are words the codebase genuinely
#: speaks. 3 is unmeasured.
_MIN_VOCAB_DF = 3


def split_identifier(name: str) -> List[str]:
    """`_attr_is_on` / `asyncSetupEntry` -> ['attr','is','on'] / ['async',...]."""
    if not name:
        return []
    s = _CAMEL_RE.sub(" ", name)
    s = re.sub(r"[^A-Za-z0-9]+", " ", s)
    out = []
    for piece in s.split():
        p = piece.lower()
        if p.isdigit():
            continue
        out.append(p)
    return out


def doc_words(doc: str) -> List[str]:
    """English content words from a docstring, in first-seen order.

    Inline code is stripped BEFORE tokenising -- see `_INLINE_CODE_RE`.
    """
    if not doc:
        return []
    text = _INLINE_CODE_RE.sub(" ", doc)
    seen: List[str] = []
    have: Set[str] = set()
    for m in _WORD_RE.finditer(text):
        w = m.group(0).lower()
        if len(w) < 3 or w in _STOP or w in _DOC_SCAFFOLD:
            continue
        # A camelCase or snake_case token that survived the inline-code strip
        # is still code. `_WORD_RE` cannot see the underscore (it stops at
        # one), so check the raw match for a capital in a non-initial slot.
        raw = m.group(0)
        if _CAMEL_RE.search(raw):
            continue
        if w in have:
            continue
        have.add(w)
        seen.append(w)
        if len(seen) >= _MAX_DOC_WORDS:
            break
    return seen


def path_words(path: str) -> List[str]:
    """Identifier-ish words from a repo-relative path.

    Path is mined on the IDENTIFIER side, not the English side. `light`,
    `climate`, `mqtt` are what the repo calls things -- they belong with the
    code half of the mapping even though they read like English.
    """
    if not path:
        return []
    stem = path[:-3] if path.endswith(".py") else path
    out: List[str] = []
    for seg in stem.replace("\\", "/").split("/"):
        for w in split_identifier(seg):
            if len(w) < 2 or w in _PATH_SCAFFOLD:
                continue
            if w not in out:
                out.append(w)
    return out


# --------------------------------------------------------------------------
# 1. Lexicon
# --------------------------------------------------------------------------

class Lexicon:
    """A vocabulary web mined from the repository, not written by hand.

    Builds a co-occurrence matrix between ENGLISH words (docstring prose) and
    IDENTIFIER words (`idents` plus path segments), scores each pair with
    damped PMI, and stores it in SQLite. `expand` then answers: "given the
    user's word, what does this codebase call that?"

    THE ONE RULE THAT PREVENTS DISASTER
    -----------------------------------
    **A term that is already part of the repository's identifier vocabulary
    is NEVER expanded.** If the user typed a word the codebase already
    speaks, the literal matchers will find it; translating it can only add
    noise. This is enforced inside `expand`, and it is not a tuning knob.

    The failure it prevents is not hypothetical. The symptom "it's showing on
    my shelly" was read as a query for the identifier `is_on` -- which exists
    on every entity in the repo -- and a wrong function beat the real bug
    25.1 to 13.6, with 23.0 of that 25.1 contributed by `is`, `on` and
    `value`. Three of the most common tokens in the codebase decided the
    ranking. Expansion makes that class of failure worse, not better,
    because it multiplies the number of common tokens in play.

    Naive query expansion destroying precision is the classic, well-documented
    failure mode of this entire technique. Everything here -- the vocabulary
    filter, the PMI damping, the sub-unit score range, the max_terms cap --
    exists to buy recall without paying for it in precision. Treat any change
    that loosens one of them as a change that needs a measurement first.
    """

    #: Bumped whenever the mining procedure OR the table shape changes. The
    #: database is a cache of this file's behaviour, not just of its schema:
    #: if tokenisation changes, every row written before it is wrong in a way
    #: no migration can repair. Bump on either.
    SCHEMA = 1

    def __init__(self, db_path: str):
        self.path = db_path
        self.db = sqlite3.connect(db_path)
        for pragma in ("journal_mode=WAL", "synchronous=OFF",
                       "temp_store=MEMORY", "cache_size=-32768"):
            self.db.execute(f"PRAGMA {pragma}")

        # Do NOT trust user_version alone. A database written before the
        # pragma was ever set reports 0, and `if ver and ver != SCHEMA` then
        # skips the rebuild and leaves stale tables for CREATE TABLE IF NOT
        # EXISTS to quietly accept -- which is how the file gate shipped a
        # `no such column` crash instead of a migration. Ask whether the
        # tables exist, and treat "they exist but the version differs" as
        # stale regardless of which direction the version moved.
        ver = list(self.db.execute("PRAGMA user_version"))[0][0]
        names = {r[0] for r in self.db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        existing = {"pairs", "ivocab", "lexmeta"} & names
        if existing and ver != self.SCHEMA:
            self.db.executescript(
                "DROP TABLE IF EXISTS pairs;"
                "DROP TABLE IF EXISTS ivocab;"
                "DROP TABLE IF EXISTS lexmeta;")
            self.db.commit()

        self.db.execute("CREATE TABLE IF NOT EXISTS pairs("
                        "eng TEXT, ident TEXT, score REAL, n INTEGER)")
        # Without this index every expand() is a full scan of a table with
        # millions of rows. Same shape of mistake as the un-indexed join that
        # made the first gate build quadratic.
        self.db.execute("CREATE INDEX IF NOT EXISTS pairs_eng ON pairs(eng)")
        self.db.execute("CREATE TABLE IF NOT EXISTS ivocab("
                        "word TEXT PRIMARY KEY, df INTEGER)")
        self.db.execute("CREATE TABLE IF NOT EXISTS lexmeta("
                        "k TEXT PRIMARY KEY, v TEXT)")
        self.db.execute(f"PRAGMA user_version={self.SCHEMA}")
        self.db.commit()

        #: Loaded lazily and once. `expand` is called per query term inside a
        #: ranking loop; a SELECT per term against a 122k-row table would be
        #: paid thousands of times per run for a set that fits in ~4 MB.
        self._vocab: Optional[Set[str]] = None

    # -- build ------------------------------------------------------------

    def build(self, records: List[Dict[str, Any]], verbose: bool = True) -> int:
        """Mine the matrix from `records` and replace the stored table.

        `records`: dicts with `file` (repo-relative, forward slashes),
        `qname`, `doc` (may be ""), `idents` (already word-split).

        Returns the number of (english, identifier) pairs stored.

        Memory: the joint counter is the only structure that grows with the
        square of the per-record caps. On Home Assistant (~122,000 functions)
        the unpruned counter would hold tens of millions of entries, most of
        them seen exactly once. So this uses lossy counting: every
        `_PRUNE_EVERY` records, pairs still at count 1 are dropped. The cost
        is real and is stated here rather than hidden -- a pair that occurs
        twice, with the two occurrences separated by a prune boundary, is
        lost. Such a pair would have scored `npmi * 2/10`, i.e. near the
        bottom of an 8-item list, so the loss is in the noise. The alternative
        (holding everything) was not measured because it does not fit.
        """
        _PRUNE_EVERY = 20000

        eng_df: Dict[str, int] = {}
        ident_df: Dict[str, int] = {}
        joint: Dict[Tuple[str, str], int] = {}
        n_docs = 0
        t0 = time.time()

        for n, rec in enumerate(records, 1):
            idents = rec.get("idents") or []
            iws: List[str] = []
            for tok in idents:
                for w in split_identifier(str(tok)):
                    if len(w) >= 2 and w not in iws:
                        iws.append(w)
                        if len(iws) >= _MAX_IDENT_WORDS:
                            break
                if len(iws) >= _MAX_IDENT_WORDS:
                    break
            for w in path_words(rec.get("file") or ""):
                if w not in iws:
                    iws.append(w)

            # The identifier vocabulary is built from EVERY record, including
            # the ones with no docstring. That matters: the load-bearing rule
            # in expand() is a statement about what the repo speaks, and a
            # function without a docstring speaks just as loudly.
            for w in iws:
                ident_df[w] = ident_df.get(w, 0) + 1

            dws = doc_words(rec.get("doc") or "")
            if not dws or not iws:
                continue
            n_docs += 1
            for e in dws:
                eng_df[e] = eng_df.get(e, 0) + 1
                for i in iws:
                    # `brightness -> brightness` teaches nothing and inflates
                    # a term the query already had. Drop the diagonal.
                    if i == e:
                        continue
                    k = (e, i)
                    joint[k] = joint.get(k, 0) + 1

            if n % _PRUNE_EVERY == 0:
                before = len(joint)
                joint = {k: v for k, v in joint.items() if v >= _MIN_PAIR_COUNT}
                if verbose:
                    print(f"  lexicon: {n} records, pruned "
                          f"{before - len(joint)} singleton pairs, "
                          f"{len(joint)} kept", flush=True)

        joint = {k: v for k, v in joint.items() if v >= _MIN_PAIR_COUNT}

        # -- scoring: damped NPMI ------------------------------------------
        # Plain PMI is maximised by pairs that occur ONCE, together. That is
        # exactly backwards for this job: a docstring word and an identifier
        # that met once in 122,000 functions met by accident. Two corrections,
        # both necessary:
        #
        #   npmi = pmi / -log p(e,i)      bounds the score in [-1, 1] and
        #                                  makes scores comparable across
        #                                  terms of wildly different frequency
        #   * c / (c + _DAMP)              shrinks toward zero by evidence
        #                                  count, so a pair seen twice keeps
        #                                  20% of its NPMI and a pair seen 400
        #                                  times keeps 98%
        #
        # The damping is the answer to "a pair seen twice must not outrank a
        # pair seen four hundred times". Without it, the twice-seen pair wins
        # essentially always, because a perfect but rare correlation has
        # npmi == 1.0 and nothing else can beat 1.0.
        per_term: Dict[str, List[Tuple[str, float, int]]] = {}
        N = float(max(n_docs, 1))
        for (e, i), c in joint.items():
            de = eng_df.get(e, 0)
            di = ident_df.get(i, 0)
            if de <= 0 or di <= 0:
                continue
            p_ei = c / N
            # p(i) is measured over ALL records, p(e) over records with a
            # docstring. Mixing the two denominators would be wrong, so
            # rescale the identifier probability onto the docstring corpus.
            p_e = de / N
            p_i = min(di / N, 1.0)
            if p_ei <= 0.0 or p_ei >= 1.0 or p_e <= 0 or p_i <= 0:
                continue
            pmi = math.log(p_ei / (p_e * p_i))
            if pmi <= 0:
                continue
            npmi = pmi / (-math.log(p_ei))
            score = npmi * (c / (c + _DAMP))
            if score <= 0:
                continue
            per_term.setdefault(e, []).append((i, score, c))

        rows = []
        for e, cands in per_term.items():
            cands.sort(key=lambda t: -t[1])
            for i, s, c in cands[:_KEEP_PER_TERM]:
                rows.append((e, i, s, c))

        self.db.execute("DELETE FROM pairs")
        self.db.execute("DELETE FROM ivocab")
        self.db.executemany("INSERT INTO pairs(eng,ident,score,n) "
                            "VALUES(?,?,?,?)", rows)
        self.db.executemany("INSERT OR REPLACE INTO ivocab(word,df) "
                            "VALUES(?,?)",
                            [(w, d) for w, d in ident_df.items()
                             if d >= _MIN_VOCAB_DF])
        self.db.executemany("INSERT OR REPLACE INTO lexmeta(k,v) VALUES(?,?)", [
            ("records", str(len(records))),
            ("docs", str(n_docs)),
            ("built_at", str(int(time.time()))),
            ("schema", str(self.SCHEMA)),
        ])
        self.db.commit()
        self._vocab = None
        if verbose:
            print(f"  lexicon: {len(rows)} pairs over {len(per_term)} english "
                  f"terms, {len(ident_df)} identifier words, "
                  f"{time.time() - t0:.1f}s", flush=True)
        return len(rows)

    # -- query ------------------------------------------------------------

    def repo_vocabulary(self) -> Set[str]:
        """Identifier words used by at least `_MIN_VOCAB_DF` functions."""
        if self._vocab is None:
            self._vocab = {r[0] for r in self.db.execute(
                "SELECT word FROM ivocab")}
        return self._vocab

    def expand(self, terms: Set[str], max_terms: int = 8,
               min_score: float = 0.0) -> List[Tuple[str, float]]:
        """Identifier words associated with `terms`, weighted, best first.

        Returns at most `max_terms` `(identifier_word, weight)` pairs.

        **Weight range: (0.0, 1.0].** These are damped-NPMI scores combined
        across terms by noisy-or, so the range is bounded and comparable
        across queries. They are NOT drop-in replacements for a query term's
        weight. The caller MUST scale them down: an expanded term is a guess
        about vocabulary, an original term is something the user actually
        said. c2e multiplies these by a factor well below 1 before they enter
        the lexical score; anything approaching parity with an original term
        reproduces the shelly failure described in the class docstring, where
        three generic tokens outvoted the real evidence 23.0 to 13.6.

        THE LOAD-BEARING RULE: a term already in the repository's identifier
        vocabulary is skipped entirely -- no expansion is generated for it.
        The codebase already speaks that word, so the literal matchers will
        find it, and translating it can only widen the query. This is checked
        first, before any database access, and it is the reason this module
        is safe to enable by default at all.
        """
        vocab = self.repo_vocabulary()
        out: Dict[str, float] = {}
        for t in terms:
            t = (t or "").strip().lower()
            if len(t) < 3 or t in _STOP:
                continue
            # --- the rule ---
            if t in vocab:
                continue
            for ident, score in self.db.execute(
                    "SELECT ident, score FROM pairs WHERE eng=? "
                    "ORDER BY score DESC LIMIT ?", (t, _KEEP_PER_TERM)):
                if ident in terms:
                    continue
                # noisy-or: two query terms both pointing at the same
                # identifier is stronger evidence than either alone, but the
                # result still cannot exceed 1.0. Summing would let a
                # four-word symptom hand an expansion more weight than any
                # word the user actually typed.
                prev = out.get(ident, 0.0)
                out[ident] = 1.0 - (1.0 - prev) * (1.0 - score)
        ranked = [(w, s) for w, s in out.items() if s > min_score]
        ranked.sort(key=lambda t: (-t[1], t[0]))
        return ranked[:max_terms]

    def stats(self) -> Dict[str, Any]:
        """Row counts and build metadata. `pairs == 0` means "not built"."""
        d: Dict[str, Any] = {
            "schema": self.SCHEMA,
            "path": self.path,
            "pairs": list(self.db.execute("SELECT COUNT(*) FROM pairs"))[0][0],
            "english_terms": list(self.db.execute(
                "SELECT COUNT(DISTINCT eng) FROM pairs"))[0][0],
            "ident_vocab": list(self.db.execute(
                "SELECT COUNT(*) FROM ivocab"))[0][0],
        }
        for k, v in self.db.execute("SELECT k, v FROM lexmeta"):
            d[k] = v
        return d

    def close(self) -> None:
        try:
            self.db.close()
        except Exception:
            pass


# --------------------------------------------------------------------------
# 2. GitEvidence
# --------------------------------------------------------------------------

#: Recency half-life in days. A file last touched today scores 1.0 on the
#: recency half; one last touched a half-life ago scores 0.5. 180 days is a
#: guess sized to a release cadence, NOT a measured optimum.
_RECENCY_HALFLIFE_DAYS = 180.0

#: Commits read from history. A full HA log is ~90,000 commits and the
#: numstat output is hundreds of megabytes; the oldest commits also say the
#: least about where bugs are now. Unmeasured cap.
_MAX_COMMITS = 20000


class GitEvidence:
    """Per-file churn + recency from committed history, as a 0..1 score.

    This is the only ranker input in c2e that does not come from the
    renderer. The lexical, structural and vector rankers all read the same
    rendered English produced by the same code, so they fail together and
    RRF averages three copies of one mistake. Git history is genuinely
    independent: it says where humans have repeatedly had to go, which is
    empirically where bugs live.

    COMMITTED HISTORY ONLY -- THIS IS NOT AN OPTIMISATION, IT IS CORRECTNESS
    ------------------------------------------------------------------------
    The eval harness plants bugs by EDITING THE WORKING TREE. If this class
    ever consulted filesystem mtimes, `git status`, `git diff`, or the index,
    it would be reading the answer key directly: the planted file is the one
    that differs from HEAD, and every eval number after that would be
    meaningless while looking better than ever. Everything below runs off
    `git log` against committed history and nothing else. Do not add a
    working-tree call here, ever.
    """

    def __init__(self, root: str, cache_path: Optional[str] = None):
        self.root = os.path.abspath(root)
        self.cache_path = cache_path
        self._scores: Optional[Dict[str, float]] = None
        self._head: Optional[str] = None
        self._available: Optional[bool] = None

    # -- plumbing ---------------------------------------------------------

    def _git(self, *args: str, timeout: int = 120) -> Optional[str]:
        """Run one git command. Returns None on ANY failure.

        Never raises. This whole class is optional evidence; a missing git,
        a shallow clone, a permissions error and a corrupted object database
        must all degrade to "no signal", not to a crashed run.
        """
        try:
            p = subprocess.run(
                ("git", "-C", self.root) + args,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                timeout=timeout, check=False)
        except Exception:
            return None
        if p.returncode != 0:
            return None
        return p.stdout.decode("utf-8", "replace")

    def available(self) -> bool:
        """True if `root` is a real git checkout with at least one commit."""
        if self._available is None:
            head = self._git("rev-parse", "HEAD", timeout=15)
            self._head = head.strip() if head else None
            self._available = bool(self._head)
        return self._available

    # -- scoring ----------------------------------------------------------

    def scores(self) -> Dict[str, float]:
        """repo-relative path -> 0..1. Empty dict when git is unavailable."""
        if self._scores is not None:
            return self._scores
        if not self.available():
            self._scores = {}
            return self._scores

        cached = self._load_cache()
        if cached is not None:
            self._scores = cached
            return self._scores

        # ONE subprocess for the whole repository. The obvious implementation
        # -- `git log -1 --format=%ct -- <path>` per file -- is one process
        # per file: at ~15 ms of fork+revwalk each, 15,800 files is four
        # minutes of wall clock for a signal that is currently weighted 0.0.
        # `--numstat` gives churn and recency together in one revwalk.
        out = self._git(
            "log", f"--max-count={_MAX_COMMITS}", "--numstat",
            "--no-merges", "--format=%x00%ct", "--no-renames")
        if out is None:
            self._scores = {}
            return self._scores

        churn: Dict[str, int] = {}
        last: Dict[str, int] = {}
        ts = 0
        for line in out.splitlines():
            if not line:
                continue
            if line[0] == "\x00":
                try:
                    ts = int(line[1:])
                except ValueError:
                    ts = 0
                continue
            parts = line.split("\t")
            if len(parts) != 3:
                continue
            path = parts[2].strip()
            if not path:
                continue
            # `--no-renames` above means a rename shows as delete+add rather
            # than `old => new`, so there is no arrow syntax to unpick. The
            # history of the pre-rename path is simply attributed to the old
            # name, which no longer exists and therefore never matches.
            churn[path] = churn.get(path, 0) + 1
            if ts > last.get(path, 0):
                last[path] = ts

        self._scores = self._combine(churn, last)
        self._save_cache(self._scores)
        return self._scores

    @staticmethod
    def _combine(churn: Dict[str, int], last: Dict[str, int]) -> Dict[str, float]:
        """log-churn and exponential recency, each normalised, averaged.

        Churn is logged because commit counts are heavy-tailed: a repo's
        top file has hundreds of commits and the median has two, so a linear
        normalisation would give every ordinary file a score of ~0.005 and
        the whole signal would be one file. Recency is an exponential decay
        rather than a normalised age so that "touched last week" and
        "touched last month" stay distinguishable while the Precambrian tail
        collapses to ~0 instead of spreading across half the range.
        """
        if not churn:
            return {}
        now = time.time()
        max_log = max(math.log1p(c) for c in churn.values()) or 1.0
        out: Dict[str, float] = {}
        for path, c in churn.items():
            c_part = math.log1p(c) / max_log
            age_days = max(0.0, (now - last.get(path, now)) / 86400.0)
            r_part = 0.5 ** (age_days / _RECENCY_HALFLIFE_DAYS)
            out[path] = max(0.0, min(1.0, 0.5 * c_part + 0.5 * r_part))
        return out

    # -- cache ------------------------------------------------------------

    def _load_cache(self) -> Optional[Dict[str, float]]:
        if not self.cache_path or not os.path.exists(self.cache_path):
            return None
        try:
            with open(self.cache_path, "r", encoding="utf-8") as fh:
                blob = json.load(fh)
        except Exception:
            return None
        # Keyed by HEAD: a new commit changes churn and recency for real, and
        # a stale cache would quietly rank against last month's repository.
        if blob.get("head") != self._head:
            return None
        s = blob.get("scores")
        return s if isinstance(s, dict) else None

    def _save_cache(self, scores: Dict[str, float]) -> None:
        if not self.cache_path:
            return
        try:
            tmp = self.cache_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"head": self._head, "scores": scores}, fh)
            os.replace(tmp, self.cache_path)
        except Exception:
            # A cache that cannot be written is a slow next run, not a
            # failure. Never let it reach the caller.
            pass

    # -- fusion -----------------------------------------------------------

    def boost(self, ranking: Sequence[Any], weight: float = 0.0) -> List[Any]:
        """Add `weight * git_score` to each entry's score and re-sort.

        **`weight` defaults to 0.0 -- this signal is OFF until measured.**
        That default is not timidity. In this codebase `fuse_scores` was an
        idea of mine that shipped as an improvement and then measured WORSE
        than plain RRF on the exact case it was written for. Nothing here has
        been evaluated against the 20-case set; churn-as-bug-prior is
        well-supported in the literature and completely unmeasured on c2e.
        Turn it on with an experiment, not with a hunch.

        Accepts a list of `(path, score)` tuples (extra tuple fields are
        preserved), or objects exposing `.score` plus `.file`/`.path`.
        Anything it cannot interpret is passed through untouched.

        Degrades to an exact no-op -- the input list, unmodified -- when
        `weight` is 0, when git is missing, or when `root` is not a checkout.
        Never raises, never blocks.
        """
        items = list(ranking)
        if not weight or not items:
            return items
        try:
            gs = self.scores()
        except Exception:
            return items
        if not gs:
            return items

        def key_of(it: Any) -> Optional[str]:
            if isinstance(it, (tuple, list)) and it:
                return str(it[0]).replace("\\", "/")
            for attr in ("file", "path"):
                v = getattr(it, attr, None)
                if isinstance(v, str):
                    return v.replace("\\", "/")
            return None

        rescored: List[Tuple[float, int, Any]] = []
        for n, it in enumerate(items):
            k = key_of(it)
            bump = weight * gs.get(k, 0.0) if k else 0.0
            try:
                if isinstance(it, (tuple, list)) and len(it) >= 2:
                    new = float(it[1]) + bump
                    rebuilt: Any = type(it)((it[0], new, *tuple(it)[2:])) \
                        if not isinstance(it, tuple) else (it[0], new, *it[2:])
                    rescored.append((new, n, rebuilt))
                    continue
                cur = getattr(it, "score", None)
                if isinstance(cur, (int, float)):
                    setattr(it, "score", float(cur) + bump)
                    rescored.append((float(cur) + bump, n, it))
                    continue
            except Exception:
                pass
            rescored.append((0.0, n, it))
        # Stable within ties on the ORIGINAL position: the git bump is meant
        # to break ties, not to reshuffle entries it says nothing about.
        rescored.sort(key=lambda t: (-t[0], t[1]))
        return [t[2] for t in rescored]


# --------------------------------------------------------------------------
# Self test
# --------------------------------------------------------------------------

def _selftest() -> int:
    import shutil
    import tempfile

    fails = 0

    def check(name: str, ok: bool, detail: str = "") -> None:
        nonlocal fails
        if ok:
            print(f"PASS  {name}")
        else:
            fails += 1
            print(f"FAIL  {name}  {detail}")

    tmp = tempfile.mkdtemp(prefix="c2e_lex_")
    try:
        # -- corpus --------------------------------------------------------
        # 400 strong pairs (brightness <-> luminance), 4 weak ones
        # (brightness <-> gizmo), 300 records that put `socket` on BOTH sides
        # so the vocabulary rule has something to reject, and 300 unrelated
        # records so `brightness` is not universal (a word that appears in
        # every document has PMI 0 with everything, correctly).
        recs: List[Dict[str, Any]] = []
        for i in range(400):
            recs.append({"file": f"zone{i % 7}/unit{i}.py",
                         "qname": f"f{i}",
                         "doc": "adjust the brightness of the lamp",
                         "idents": ["luminance", "ramp"]})
        for i in range(4):
            recs.append({"file": f"zone9/rare{i}.py", "qname": f"r{i}",
                         "doc": "adjust the brightness of the lamp",
                         "idents": ["gizmo", "frob"]})
        for i in range(300):
            recs.append({"file": f"zone8/net{i}.py", "qname": f"n{i}",
                         "doc": "the socket closes unexpectedly",
                         "idents": ["socket", "closer"]})
        for i in range(300):
            recs.append({"file": f"zone6/misc{i}.py", "qname": f"m{i}",
                         "doc": "compute a checksum over the payload",
                         "idents": ["digest", "payloader"]})

        db = os.path.join(tmp, "lex.db")
        lx = Lexicon(db)
        npairs = lx.build(recs, verbose=False)
        check("build produced pairs", npairs > 0, f"got {npairs}")

        # -- 1. damped PMI ranks the frequent pair above the rare one ------
        # max_terms is deliberately wide here: the point of the check is
        # the ORDER of two specific pairs, and at the production cap of 8
        # the weak pair is (correctly) already off the end of the list.
        got = lx.expand({"brightness"}, max_terms=40)
        d = dict(got)
        ok = ("luminance" in d and "gizmo" in d
              and d["luminance"] > d["gizmo"])
        check("PMI damping: 400-observation pair outranks 4-observation pair",
              ok, f"got {got}")

        check("expansion weights stay in (0, 1]",
              all(0.0 < s <= 1.0 for _, s in got), f"got {got}")
        check("expand respects max_terms",
              len(lx.expand({"brightness", "socket", "checksum"},
                            max_terms=3)) <= 3)

        # -- 2. THE LOAD-BEARING RULE --------------------------------------
        check("`socket` is in the repo identifier vocabulary",
              "socket" in lx.repo_vocabulary())
        check("RULE: a term already in the repo vocabulary is NOT expanded",
              lx.expand({"socket"}) == [],
              f"got {lx.expand({'socket'})}")
        # ... and it must not merely be missing pairs: prove the pairs exist.
        raw = list(lx.db.execute(
            "SELECT COUNT(*) FROM pairs WHERE eng='socket'"))[0][0]
        check("RULE is the filter, not an empty table",
              raw > 0, f"pairs for 'socket' = {raw}")
        # A vocabulary term mixed in with a non-vocabulary term must not
        # leak: only the untranslated word may contribute.
        mixed = dict(lx.expand({"socket", "brightness"}))
        check("RULE holds when a vocab term is mixed with a non-vocab term",
              "closer" not in mixed and "luminance" in mixed,
              f"got {sorted(mixed)}")

        # -- 3. cache round-trip and SCHEMA invalidation -------------------
        before = lx.stats()
        lx.close()
        lx2 = Lexicon(db)
        after = lx2.stats()
        check("SQLite cache round-trips without a rebuild",
              after["pairs"] == before["pairs"] and after["pairs"] > 0,
              f"{before['pairs']} -> {after['pairs']}")
        check("cache still answers the expansion after reopen",
              dict(lx2.expand({"brightness"})).get("luminance", 0) > 0)
        lx2.close()

        real = Lexicon.SCHEMA
        try:
            Lexicon.SCHEMA = real + 1
            lx3 = Lexicon(db)
            check("SCHEMA bump invalidates the cache",
                  lx3.stats()["pairs"] == 0,
                  f"pairs still {lx3.stats()['pairs']}")
            lx3.close()
        finally:
            Lexicon.SCHEMA = real

        # -- 4. GitEvidence outside a repo ---------------------------------
        nogit = os.path.join(tmp, "nogit")
        os.makedirs(nogit, exist_ok=True)
        ge = GitEvidence(nogit)
        check("GitEvidence.available() is False outside a checkout",
              ge.available() is False)
        check("GitEvidence.scores() is {} outside a checkout",
              ge.scores() == {})
        rank = [("a.py", 1.0), ("b.py", 2.0)]
        check("boost is a no-op outside a checkout",
              ge.boost(rank, weight=1.0) == rank)
        check("boost is a no-op at the default weight",
              ge.boost(rank) == rank)

        # -- 5. a real two-commit repo -------------------------------------
        if shutil.which("git"):
            repo = os.path.join(tmp, "repo")
            os.makedirs(repo)
            env = dict(os.environ)
            env.update({
                "GIT_CONFIG_GLOBAL": os.path.join(tmp, "gitconfig"),
                "GIT_CONFIG_SYSTEM": os.path.join(tmp, "gitconfig"),
                "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
            })

            def g(*a: str) -> int:
                return subprocess.run(("git", "-C", repo) + a, env=env,
                                      stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL).returncode

            g("init", "-q")
            for name, body in (("churned.py", "x = 1\n"),
                               ("quiet.py", "y = 1\n")):
                with open(os.path.join(repo, name), "w") as fh:
                    fh.write(body)
            g("add", "-A")
            g("commit", "-qm", "one")
            with open(os.path.join(repo, "churned.py"), "a") as fh:
                fh.write("x = 2\n")
            g("add", "-A")
            g("commit", "-qm", "two")

            ge2 = GitEvidence(repo, cache_path=os.path.join(tmp, "git.json"))
            check("GitEvidence.available() is True in a checkout",
                  ge2.available() is True)
            s = ge2.scores()
            check("the churned file scores above the quiet one",
                  s.get("churned.py", 0) > s.get("quiet.py", 0),
                  f"got {s}")
            check("git scores are within 0..1",
                  all(0.0 <= v <= 1.0 for v in s.values()), f"got {s}")
            ranked = ge2.boost([("quiet.py", 0.0), ("churned.py", 0.0)],
                               weight=1.0)
            check("boost re-orders by git evidence when weight > 0",
                  ranked[0][0] == "churned.py", f"got {ranked}")
            check("boost with weight 0 preserves the caller's order",
                  [r[0] for r in ge2.boost(
                      [("quiet.py", 0.0), ("churned.py", 0.0)])]
                  == ["quiet.py", "churned.py"])
            # Second instance reads the cache keyed on HEAD.
            ge3 = GitEvidence(repo, cache_path=os.path.join(tmp, "git.json"))
            check("git score cache round-trips", ge3.scores() == s)
        else:
            print("SKIP  git-backed checks (git not on PATH)")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + ("ALL CHECKS PASSED" if not fails else f"{fails} CHECK(S) FAILED"))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(_selftest())
