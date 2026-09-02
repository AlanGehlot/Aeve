# The three prompts, exactly as run

Blind test protocol. The model sees **one prompt file** and returns **one JSON
object**. It gets no source tree, no `cases.json`, no ground truth — everything
it needs is in the file.

## The files

| file | size | ~tokens | what it contains |
|---|---|---|---|
| `hybrid0_prompt.txt` | 18 KB | 5.3k | the MAP — folder/file/candidate-count/rank. 8 cases whose pool exceeded 80 functions. |
| `hybrid1_prompt.txt` | 212 KB | 62k | the GRAPH — per function: signature, decisions, what each gates, calls. All 20 cases, ~60 functions each. **No source.** |
| `hybrid2_prompt.txt` | 201 KB | 59k | the SOURCE of the 10 functions shortlisted by pass 1. All 20 cases. |

## Instruction given to the model, verbatim

> Read exactly one file and write exactly one file. Nothing else.
>
> READ: `<prompt file>`
> WRITE: `<reply file>`
>
> The file you read contains the full task and required output format. Follow it
> exactly. It is large; paging through that same file with multiple Reads is fine.
>
> HARD CONSTRAINTS — violating these invalidates the experiment:
> - Do NOT read, open, list, grep, or glob anything else. In particular do NOT
>   touch the source tree, any `.py` file, `cases.json`, `dirs.json`,
>   `symptoms.json`, or anything under `inject/`.
> - Reason only from what is in that file. Do not look for source code.
>
> Reply with one line: how many cases you answered. Nothing else.

For pass 2 add:

> Pay particular attention to the `confirmed` field: set it true ONLY when you
> substituted values from the report and reproduced the reported wrong
> behaviour. An honest false is more valuable than an optimistic true.

## Expected replies

    hybrid0_reply.json  {"0": ["path/to/file.py", ...], ...}          <= 4 files per case
    hybrid1_reply.json  {"0": ["file.py::func", ...], ...}            10 functions per case
    hybrid2_reply.json  {"0": {"file": "path.py", "line": 29,
                               "confirmed": true, "why": "...", "fix": "..."}}

## IMPORTANT if you swap the model

`hybrid0_prompt.txt` and `hybrid1_prompt.txt` are model-independent — run them
as they are.

`hybrid2_prompt.txt` is **derived from my pass-1 answer**: it contains the source
of the functions *my* run shortlisted. To test another model end to end, put its
replies in `out/` and re-run `python hybrid.py`, which regenerates pass 2 from
that model's own shortlist and then scores everything. Using this file as-is
tests pass 2 in isolation on my shortlist, which is still a valid comparison,
just a different one.

## What mine scored

    PASS 1   target in the model's 10        20/20     first: 11/20
    PASS 2   correct FILE                    18/20
             correct LINE (+-1)              16/20
             claimed CONFIRMED               15/17 correct
             claimed unconfirmed              1/3  correct

Two of the pass-2 misses are one swap: case 9 got case 13's answer and vice
versa, both correct, wrong case numbers. That is an artifact of answering 20
cases in a single call. De-swapped it is 20/20 file, 18/20 line. If you run one
case per call it cannot happen — and that is how it would run in production.

## Scoring

`python hybrid.py` with all three replies in `out/` prints the table above.
Ground truth is `ha/cases.json` or `inject/cases.json`; the model never sees it.
