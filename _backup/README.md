# _backup

Two snapshots, taken 2026-08-30, before the Rust aggregation port begins.

## original_agent/
The files as they were BEFORE anything in this session touched them. These are
the pre-existing Aeve files, so this is the only copy of them that is not mine.

    executor.py      -> thinking/executor.py       (before the find_bug web lane)
    find_bug.json    -> thinking/tools_json/find_bug.json
    c2e_web.py       -> c2e_web.py                 (SCHEMA 8, before the
                                                    numeric-literal tokeniser
                                                    fix, func_of, --func,
                                                    --dirs/--prefer, the
                                                    function counting)

## pre_rust_port/
The current working state: everything as it stands with the token-web lane
wired and verified, and the Rust tokeniser + declared_in ported and diffed to
zero. This is the rollback point if the aggregation port goes wrong.

    c2e_web.py       SCHEMA 9
    c2e_llm.py       pool_lines / embed_rank_lines
    c2e_embed.py     int8 ONNX encoder (built, unused -- embedder was dropped)
    c2e_fts.py       FTS5 over functions (built, wired to nothing)
    func_prompts.py  one-shot and two-stage prompt builders
    dir_pick.py      path-only directory chooser
    executor.py      thinking/executor.py, with the web lane
    web_locator.py   thinking/web_locator.py
    find_bug.json    thinking/tools_json/find_bug.json

## Restoring

Copy the file back over its path above. `c2e_web.py` is the one that matters:
the query side scores 20/20 on ha_core and 48/48 on ansible held-out, and the
aggregation port rewrites how its tables are stored, which is the first change
in this whole effort that touches code already known to work.

Note the SCHEMA number. `c2e_web.SCHEMA` is in every cache filename AND checked
on load, so rolling c2e_web.py back from 9 to 8 makes the current .pkl caches
unreachable rather than silently wrong -- which is the behaviour you want, but
it means the first run after a rollback rebuilds.
