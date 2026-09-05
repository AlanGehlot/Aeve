"""Repository history as a ranking signal.

Two independent, general mechanisms. Both answer the same question -- "which
files does the past make more likely?" -- from different halves of a commit:

    recency()       WHEN a file was last touched.
    MessageVocab    WHAT the developer WROTE about touching it.

Both return a `{relpath: multiplier}` dict for `web_locator.candidate_functions
(file_mul=...)`. Neither knows anything about a language, a project layout, or
a file extension: a commit names paths, and that is all either one reads.

BOTH RETURN {} WHEN THERE IS NO HISTORY, and that is the point rather than a
fallback. A tree with no `.git`, a shallow clone, or a corpus whose only recent
commit is the injected bug must get no signal at all -- otherwise the mechanism
scores itself.
"""
import os, re, subprocess, math, time
from collections import defaultdict

_STOP = set("""a an the and or but if then else for while of in on at to from by with
without into onto is are was were be been being do does did done have has had not no
this that these those it its as such can could should would may might must will shall
when where which who whom what how why all any some more most other than only just so
very too also about after before over under again further once here there both each few
nor own same s t don now i we you he she they them his her their our us me my your
fix fixes fixed bug crash issue error patch add adds added remove removes removed
update updates updated change changes changed test tests use uses used make makes made
support new revert reland nfc pr commit review revision differential llvm""".split())

_TOK = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
_CAMEL = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z0-9]*|[a-z0-9]+")


def _words(text):
    out = set()
    for m in _TOK.findall(text or ""):
        for p in _CAMEL.findall(m):
            p = p.lower()
            if len(p) > 2 and p not in _STOP and not p.isdigit():
                out.add(p)
    return out


def _git(root, *args, timeout=900):
    try:
        r = subprocess.run(("git", "-C", root) + args, capture_output=True,
                           text=True, errors="replace", timeout=timeout)
    except Exception:
        return None
    return r.stdout if r.returncode == 0 else None


def has_history(root) -> bool:
    return _git(root, "rev-parse", "--git-dir", timeout=30) is not None


def _prefix(root):
    """Where the corpus root sits inside the repository.

    A corpus root is very often a subdirectory of the checkout -- `flang/` of
    llvm-project, `src/` of anything. Git reports paths from the repository
    root, this module must report them from the corpus root, and the log must
    be limited to the corpus or it reads a hundred times more history than the
    search will ever rank.
    """
    p = _git(root, "rev-parse", "--show-prefix", timeout=30)
    return (p or "").strip()


def _log(root, at, since, body=False, limit=None):
    """Commits reachable from `at` (default HEAD), newest first.

    Yields (unix_time, message, [paths]). `at` is what keeps the benchmark
    honest: asked for the parent of a fix, this must not see the fix.
    """
    fmt = "@@@%ct\x01%s\x01%b\x01" if body else "@@@%ct\x01%s\x01\x01"
    args = ["log", "--no-merges", f"--format={fmt}", "--name-only"]
    if since:
        args.append(f"--since={since}")
    if limit:
        args.append(f"-n{int(limit)}")
    args.append(at or "HEAD")
    #: `-- .` is what makes this affordable AND correct: it reads only the
    #: history of the corpus being searched, not of every sibling project that
    #: happens to share the checkout.
    args += ["--", "."]
    raw = _git(root, *args)
    if not raw:
        return
    pre = _prefix(root)
    n = len(pre)
    for chunk in raw.split("@@@")[1:]:
        p = chunk.split("\x01")
        if len(p) < 4:
            continue
        try:
            ts = int(p[0])
        except ValueError:
            continue
        files = []
        for l in p[3].strip().split("\n"):
            l = l.strip()
            if not l:
                continue
            if n and l.startswith(pre):
                l = l[n:]
            elif n:
                continue
            files.append(l)
        yield ts, (p[1] + "\n" + p[2]), files


# --------------------------------------------------------------- mechanism 1

def recency(root, at=None, half_life_days: float = 60.0,
            weight: float = 2.0, since=None, touch_cap: int = 40):
    """A file touched recently is a likelier home for a NEW report.

    Exponential decay on the last-touch time, scaled into [1, weight]. The
    reference clock is the newest commit in range, not wall time -- checked out
    at some point in history, "now" is that point.

    `touch_cap` drops commits that touch more files than that. A tree-wide
    rename or a formatting sweep touches everything and dates everything; it
    says nothing about where a bug lives.
    """
    last = {}
    newest = 0
    for ts, _msg, files in _log(root, at, since or "1 year ago"):
        if not files or len(files) > touch_cap:
            continue
        newest = max(newest, ts)
        for f in files:
            if ts > last.get(f, 0):
                last[f] = ts
    if not last:
        return {}
    hl = max(1.0, half_life_days) * 86400.0
    span = max(1.0, weight - 1.0)
    return {f: 1.0 + span * math.exp(-(newest - ts) / hl * math.log(2))
            for f, ts in last.items()}


# --------------------------------------------------------------- mechanism 2

class MessageVocab:
    """Commit messages as a bridge from report English to file paths.

    The gap this addresses is the one the vocabulary bridge exists for: a
    report says "spurious error for VOLATILE actual argument", and no file is
    named `volatile.cpp`. But somebody, at some point, wrote a commit message
    containing the word "volatile" and touched the file that handles it. The
    history is a corpus of English-to-path pairs the project wrote about
    itself, for free, and nobody asked it.

    Ranking is plain idf-weighted overlap: a query word that appears in three
    commits is worth far more than one that appears in nine hundred.
    """

    def __init__(self, root, at=None, since="2 years ago",
                 touch_cap: int = 25, min_df: int = 1, max_df_frac=0.05,
                 damp: float = 5.0):
        self.root = root
        self.damp = damp
        self.word_files = defaultdict(lambda: defaultdict(float))
        self.file_mass = defaultdict(float)
        self.n_commits = 0
        self.build_s = 0.0
        t0 = time.perf_counter()
        seen_word_commits = defaultdict(int)
        for ts, msg, files in _log(root, at, since, body=True):
            files = [f for f in files if f]
            if not files or len(files) > touch_cap:
                continue
            self.n_commits += 1
            ws = _words(msg)
            if not ws:
                continue
            #: A commit that touches eight files is eight weaker pieces of
            #: evidence than one that touches one, not eight equal ones.
            share = 1.0 / len(files)
            for f in files:
                self.file_mass[f] += 1.0
            for w in ws:
                seen_word_commits[w] += 1
                wf = self.word_files[w]
                for f in files:
                    wf[f] += share
        #: A word in 5% of all commits ("openmp" in flang) points nowhere.
        #: Same diffuse-word law as the identifier side, same reason.
        cut = max(3, int(self.n_commits * float(max_df_frac)))
        self.df = {}
        for w, c in seen_word_commits.items():
            if c < min_df or c > cut:
                self.word_files.pop(w, None)
            else:
                self.df[w] = c
        self.build_s = time.perf_counter() - t0

    def score(self, text):
        """report text -> {relpath: raw score}"""
        n = max(2, self.n_commits)
        out = defaultdict(float)
        for w in _words(text):
            wf = self.word_files.get(w)
            if not wf:
                continue
            idf = math.log(n / (1.0 + self.df.get(w, 1)))
            if idf <= 0:
                continue
            for f, v in wf.items():
                out[f] += idf * v
        #: DIVIDE BY HOW OFTEN THE FILE IS TOUCHED AT ALL. Without this the
        #: ranking is a churn list: `Lower/Bridge.cpp` is in 800 commits, so
        #: it accumulates mass from every word in the language and wins every
        #: query. The question is not "was this file mentioned near these
        #: words" but "is this file DISTINCTIVELY about them" -- the same
        #: concentration-not-presence test the identifier side already makes.
        k = float(self.damp)
        res = {}
        for f, v in out.items():
            m = self.file_mass.get(f, 0.0)
            #: sqrt(m)/(m+k) is the two corrections in one term. Dividing by
            #: sqrt(m) removes the churn advantage; multiplying by m/(m+k)
            #: puts it back for files with no track record at all, so a file
            #: touched once by one lucky word cannot outrank a file the
            #: project has described this way twenty times.
            res[f] = v * math.sqrt(m) / (m + k) if m > 0 else 0.0
        return res

    def multipliers(self, text, weight: float = 2.0, top: int = 60):
        """report text -> {relpath: multiplier in [1, weight]}"""
        sc = self.score(text)
        if not sc:
            return {}
        rows = sorted(sc.items(), key=lambda kv: -kv[1])[:max(1, top)]
        hi = rows[0][1] or 1.0
        span = max(0.0, weight - 1.0)
        return {f: 1.0 + span * (v / hi) for f, v in rows if v > 0}


def churn(root, at=None, weight: float = 2.0, since="1 year ago",
          touch_cap: int = 40):
    """CONTROL FOR `recency`: how OFTEN a file was touched, ignoring when.

    Recency and churn agree on almost every actively-developed file, so a gain
    from `recency` means nothing until this arm is run beside it. If churn
    scores the same, the mechanism is a hot-files prior wearing a clock.
    """
    n = defaultdict(int)
    for ts, _msg, files in _log(root, at, since):
        if not files or len(files) > touch_cap:
            continue
        for f in files:
            n[f] += 1
    if not n:
        return {}
    hi = math.log(1 + max(n.values()))
    span = max(0.0, weight - 1.0)
    return {f: 1.0 + span * (math.log(1 + c) / hi) for f, c in n.items()}
