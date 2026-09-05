# aeve_graph — repo-wide symbol graph with generic import resolution

Fixes the read side: you no longer need to know which file a symbol lives in.

## What it does

Indexes a whole repo into a typed graph — nodes are symbols, edges are typed
relations — then resolves imports to actual files **without any per-language
resolution code**.

```
nodes    id, path, lang, kind, name, qname, line_span, batch_span, signature, parent_id
edges    CONTAINS  (module → class → method)
         IMPORTS   (resolved, with a confidence score)
         INHERITS  (resolved)
```

## The resolver (tier 3)

Import strings are matched against the index rather than the filesystem:

1. **Tokenize** the module string on a universal separator set — `. / \ ::`.
   `..core.base` → `[core, base]` · `crate::core::base` → `[core, base]` ·
   `example.com/app/core` → `[example, com, app, core]`
2. **Suffix-match** against every indexed path, scored by trailing segments in
   common. Both the *file* path and its *containing directory* are scored —
   JS/Python imports name a file, Go/Java name a package. File matches win ties.
3. **Verify with the graph.** `from .ctx import AppContext` doesn't just need a
   file ending in `ctx`; it needs one that CONTAINS a node named `AppContext`.
   That check uses our own node table, so it works identically in every
   language and collapses almost all ambiguity.
4. **Proximity tie-break** for relative imports.

Confidence is reported: 1.0 = unique suffix match verified by containment,
0.9 = unique suffix match, 0.8 = package directory, 0.7 = nearest-to-importer,
0.4 = ambiguous. Unresolved means stdlib/third-party, which is correct.

## Measured

**Python, flask, against computable ground truth** (a relative import has a
deterministic answer, computed independently from the filesystem):

```
python relative imports with ground truth : 117
  resolved                                : 113  (97%)
  resolved CORRECTLY                      : 113  (97%)   0 wrong
  graph-verified (confidence 1.0)         : 111
all imports 304, unresolved 163 (stdlib/third-party — correct to skip)
parse 0.11s · resolve 0.02s · 23 files · 527 nodes
```

**Generalization — same resolver, zero code changes:**

| lang | import | resolved to | conf |
|---|---|---|---|
| go | `example.com/app/core` | `go/core/widget.go` | 0.9 |
| java | `com.example.core.Widget` | `java/com/example/core/Widget.java` | 0.9 |
| rust | `crate::core::base` + `Widget` | `rust/src/core/base.rs` | 1.0 |
| typescript | `../core/base` + `Gadget` | `ts/src/core/base.ts` | 1.0 |
| typescript | `../core` + `Registry` | `ts/src/core/index.ts` | 1.0 |

## Language support

`queries/<lang>-relations.scm`, validated to compile and capture on real code:

python · javascript · typescript · java · go · rust · ruby · php · c · cpp ·
kotlin · swift · scala

Capture convention — the only contract:

```
@import.module   module path / name
@import.name     imported symbol   (pair it with @import.module in ONE pattern)
@inherit.child   deriving type
@inherit.base    base type / interface
```

**The design rule:** no tree-sitter node type name may appear in a `.py` file.
If you ever write `if lang == "..."` in `resolve.py`, the approach has broken.
Adding a language = one `.scm` + one `conventions.json` entry. Languages with
no `relations.scm` still get nodes + CONTAINS from `tags.scm` and degrade to
name matching — i.e. aider's level, never worse.

## Usage

```bash
python3 aeve_graph/index.py /path/to/repo repo.db --fresh   # build
python3 aeve_graph/index.py /path/to/repo repo.db           # incremental
python3 eval_resolver.py /path/to/py/repo out.db            # accuracy
python3 validate_queries.py                                 # query health
```

Incremental is hash-keyed per file: re-running on an unchanged repo parses 0
files. Verified 40/40 cached on a second pass.

## Caching and incremental updates

Change detection tries the cheapest test first:

1. **git** — if the repo is a git checkout and a HEAD was recorded, ask
   `git diff --name-status -M <old> HEAD` plus `git status --porcelain`.
   This is the only method that reports **deletions and renames** for free.
2. **stat** — otherwise walk, and skip any file whose `(mtime, size)` matches
   what was stored. The file is never opened.
3. **hash** — if stat differs, read and hash. Touching a file without changing
   its contents costs one read and no parse.

Resolution is incremental too. Import/inherit edges are recomputed only for
changed files; if the **file set** changed (something added or deleted), a
previously unresolvable import may now resolve, so everything is redone.

Measured on litellm (1756 files, 48,880 nodes):

```
cold build                 53.4 s
no-op rerun                 0.19 s   parsed 0, cached 1756, resolve skipped
touch a file (same bytes)   0.21 s   1 hash, 0 parses
edit one file               0.91 s   1 parse, partial resolve
```

Deletions are pruned in both stat mode and git mode. Verified: remove a file,
its nodes leave the index on the next run.

## Known gaps

- `TYPED_AS` edges (annotations → class) not implemented yet — that's the next
  resolution case after `self.` and imports.
- `CALLS` edges not implemented; noisiest, add last, useful mainly for ranking.
- Alias configs (`tsconfig.json` paths, webpack) are not read. That's a JSON
  loader per ecosystem, not a resolver change.
- `INHERITS` resolution is weak when a base-class name is defined in several
  files and isn't imported — currently 1/16 on Aeve's own source. It needs the
  IMPORTS edges consulted first; on flask it does far better (22/36).
- Go/Rust qualified names can double up (`Button.Button`) where tags.scm
  captures overlap. Cosmetic, but it affects qname lookups.
- Watch for the byte-vs-character trap: tree-sitter returns BYTE offsets, so
  every slice must be taken from `src_bytes`, never the decoded `str`. Slicing
  the string silently corrupts names in any file containing non-ASCII bytes,
  and pure-ASCII test repos will never reveal it.
