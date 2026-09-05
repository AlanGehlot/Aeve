# memweb (Rust)

A port of `memweb.py`. Zero dependencies — no crates, no C toolchain, nothing
to fetch. `cargo build --release` and it runs.

## Verified against the Python

Same corpus, 10,020 records:

```
structure     python     rust
records        10020    10020
lines          40120    40120
tokens         10506    10506
postings      654868   654868
with tags      10020    10020
with links        40       40
```

40 single-channel query runs across 20 queries (query channel and bridge
channel separately):

```
order mismatches            0
worst score difference   5.3e-15
```

That is float noise, not a porting difference.

## Speed

```
                      python      rust    speedup
index build           3906 ms    251 ms     15.5x
score / query        694.5 ms    8.6 ms     80.8x
peak memory             76 MB      9 MB      8.4x
```

Measured on 2 CPUs. `threads_for(n_lines, want)` sizes the pool to the work —
`min(cpus, 1 + lines/20000)` — so a small corpus does not pay to start threads
it cannot use. Scaling on this corpus: 1 thread 15.1 ms, 2 threads 14.3 ms,
auto 8.6 ms.

## Use

```
memweb build <corpus_dir>
memweb query <corpus_dir> [--keep N] [--threads N] [--follow N]
```

`query` reads CHANNELS from stdin, one per line, each a space-separated list
of `token:closeness`. The first line is the query's own tokens; further lines
are the bridge and anything else. They are scored separately and the pools
interleaved — merging them into one map is the thing that measured worse.

```
$ printf 'chair:1 broken:1\ndamaged:1 refund:1\n' \
    | memweb query corpus --keep 5
00116   4.22...   shopping chair arrived
...
```

Output is `id <TAB> score <TAB> tags`. Links are followed by default;
`--follow 0` turns them off for an ablation.

## What is NOT here

`Web.expand` — the local window dictionary. Measured negative four times on
prose, so porting it would only make it faster to be wrong. `fts.py` stays in
Python: it is a thin wrapper over SQLite's own FTS5 and has nothing to gain.
