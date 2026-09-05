# L2D 20-bug flow prompt

**One prompt, one paste.** Everything below the rule goes to the model in a
single message: the instructions, four worked examples, then the twenty real
reports. It is not three prompts — the examples are worked illustrations, and
they are labelled as such so neither you nor the model mistakes them for cases.
Save the reply as `replies.json`, then run `run_l2d.bat`.

The codebase is a **custom DSL compiler/transpiler plus a Ludo board game**,
written in Python. The model has never seen it and must not be told anything
else about it -- that is the entire point of the test.

---


You are given bug reports filed against a codebase you cannot see.

For each report, describe the **shape of the function that contains the bug** —
not the fix, not the cause. Something else will search the codebase; your job is
to say what the buggy function *looks like* so that description can be matched
against real functions structurally.

## Output format

Reply with **a JSON array and nothing else** — no prose, no markdown fences.
One object per report, in the same order, each carrying the report's `id`:

```json
[
  {"id": 0, "possible_names": [...], "name_confidence": 0.0, "paths": [...]},
  {"id": 1, "possible_names": [...], "name_confidence": 0.0, "paths": [...]}
]
```

### Fields

- **`possible_names`** — 1 to 12 identifiers the buggy function might plausibly
  be called. Ten is fine; extra guesses cost nothing.
- **`name_confidence`** — a number from 0.0 to 1.0. `0.0` if the report gives
  you no idea what anything is called; `1.0` if it names the function outright.
  This is read literally: a low value makes the ranker lean on the structure you
  describe instead of on the names, so guessing high when you are unsure is
  actively harmful.
- **`paths`** — 1 to 8 **execution paths** through the function. Each is
  `{"note": "...", "ops": [...]}` with 2 to 32 operations in execution order.

### One operation

```json
{"kind": "...", "target": "...", "callee": "...", "args": [...], "operator": "..."}
```

`kind` is required; everything else is optional and included only when it
applies.

**`kind` must be exactly one of:**

```
ASSIGN  CALL  RETURN  RAISE  BRANCH_TRUE  BRANCH_FALSE  LOOP_BODY
TRY  EXCEPT  FINALLY  WITH  ASSERT  YIELD  AUGASSIGN  BREAK  CONTINUE
```

**`operator` must be exactly one of:**

```
comparison   Eq  NotEq  Lt  LtE  Gt  GtE  In  NotIn  Is  IsNot
arithmetic   Add  Sub  Mult  Div  FloorDiv  Mod  Pow  BitAnd  BitOr
boolean      And  Or  Not
```

**`target`, `callee` and each entry of `args`** are either

- a **slot** — `v0`, `v1`, `v2` for values, `f0`, `f1` for functions — when you
  cannot name the thing, or
- a **real guessed identifier** — `timeout`, `connect`, `retries` — when the
  report gives you a reason to expect that name, or
- one of the constants `CONST`, `NONE`, `TRUE`, `FALSE`.

Reuse the same slot for the same thing within a path. That consistency is
exactly what gets matched — `f(v0, v1)` matching `f(v0, v1)` is evidence,
`f(v0, v1)` matching `f(v3, v7)` is not.

**Naming honestly is free.** A slot costs you nothing; an invented name that
turns out wrong costs accuracy. Use real names only when the report suggests
them.

## Rules the validator enforces

A reply breaking any of these is rejected:

1. Every `kind` and every `operator` is from the lists above. Nothing invented.
2. Each path has **at least 2 operations**. A single `RETURN` is not a flow.
3. At least one operation across the whole flow is **not** a `RETURN`, `BREAK`
   or `CONTINUE`. "It returns something" describes nothing.
4. If you use `operator`, `args` has **exactly 2** entries.
5. **If any path uses `BRANCH_TRUE` or `BRANCH_FALSE`, you must give at least 2
   paths** — the condition going one way is one path, the other way is another.
   A branch you do not enumerate cannot be matched.
6. `name_confidence` is a number between 0.0 and 1.0.
7. Identifiers are plain — letters, digits, underscore. No spaces, no
   punctuation, no `%placeholders%`.

## How to think about it

The bug is usually a small edit to a single line — a comparison flipped, a
boundary off by one, a wrong dictionary key, a missing `await`, the wrong
exception caught, an inverted return. The report describes an **effect**;
work backwards to the operation that would produce it, then describe the
function that performs that operation.

Getting the **comparison operator** right is worth more than any name: `GtE`
against `GtE` is strong evidence, and it is precisely what separates the buggy
version from the correct one in an off-by-one.

**Every report gets its own answer.** Two different reports producing identical
structures means you are not reading them. A batch of identical flows is
rejected outright.

## Examples

Four worked examples follow, then the twenty real reports. **The examples are
illustrations — do not produce output for them.**

### Example 1 of 4 — NOT a real report, do not answer this one

> Adding entries to the cache silently stops working once it fills up. No error,
> the value just isn't there afterwards.

```json
{
  "id": 0,
  "possible_names": ["put", "set", "add", "insert", "store"],
  "name_confidence": 0.55,
  "paths": [
    {"note": "capacity reached, refuses",
     "ops": [
       {"kind": "CALL", "callee": "len", "args": ["v0"]},
       {"kind": "BRANCH_TRUE", "operator": "GtE", "args": ["v1", "limit"]},
       {"kind": "RETURN", "args": ["FALSE"]}
     ]},
    {"note": "room left, stores it",
     "ops": [
       {"kind": "CALL", "callee": "len", "args": ["v0"]},
       {"kind": "BRANCH_FALSE", "operator": "GtE", "args": ["v1", "limit"]},
       {"kind": "ASSIGN", "target": "v2", "args": ["v3"]},
       {"kind": "RETURN", "args": ["TRUE"]}
     ]}
  ]
}
```

*Why:* "silently stops" points at a guard returning early rather than raising,
so both sides of that guard are enumerated. `limit` is named because the report
implies a capacity; the container and the value are slots.

### Example 2 of 4 — NOT a real report, do not answer this one

> A timeout error occurs during the initial data sync, and after that the client
> is left in a broken state instead of reconnecting.

```json
{
  "id": 1,
  "possible_names": ["sync", "connect", "initialize", "setup", "start"],
  "name_confidence": 0.4,
  "paths": [
    {"note": "connects and syncs",
     "ops": [
       {"kind": "TRY"},
       {"kind": "CALL", "callee": "connect", "args": ["v0"]},
       {"kind": "CALL", "callee": "f0", "args": ["v0", "timeout"]},
       {"kind": "RETURN", "args": ["TRUE"]}
     ]},
    {"note": "times out and gives up without cleaning up",
     "ops": [
       {"kind": "TRY"},
       {"kind": "EXCEPT", "args": ["TimeoutError"]},
       {"kind": "CALL", "callee": "f1", "args": ["v0"]},
       {"kind": "RETURN", "args": ["FALSE"]}
     ]},
    {"note": "fails hard",
     "ops": [
       {"kind": "EXCEPT", "args": ["v1"]},
       {"kind": "RAISE", "callee": "ConnectionError", "args": ["v1"]}
     ]}
  ]
}
```

*Why:* a timeout leaving broken state means the error path is where the bug
lives, so the handlers are given their own paths. Note there is no branch here,
so the two-path rule does not apply — the paths come from the exception
structure instead.

### Example 3 of 4 — NOT a real report, do not answer this one

> The exported report is missing the last row every time.

```json
{
  "id": 2,
  "possible_names": ["export", "write_rows", "render", "dump", "to_csv"],
  "name_confidence": 0.35,
  "paths": [
    {"note": "iterates and accumulates",
     "ops": [
       {"kind": "ASSIGN", "target": "v0", "args": ["CONST"]},
       {"kind": "LOOP_BODY", "args": ["v1"]},
       {"kind": "CALL", "callee": "append", "args": ["v0", "v2"]},
       {"kind": "RETURN", "args": ["v0"]}
     ]},
    {"note": "stops one short",
     "ops": [
       {"kind": "CALL", "callee": "len", "args": ["v1"]},
       {"kind": "CALL", "callee": "range", "args": ["v3"]},
       {"kind": "LOOP_BODY", "args": ["v4"]},
       {"kind": "AUGASSIGN", "target": "v0", "operator": "Add", "args": ["v0", "v2"]},
       {"kind": "RETURN", "args": ["v0"]}
     ]}
  ]
}
```

*Why:* "missing the last row" is an off-by-one, so both a direct iteration and
an index-arithmetic version are offered — two plausible shapes of the same bug,
and whichever the codebase actually uses will match one of them.

### Example 4 of 4 — NOT a real report, do not answer this one

> My camera is broken.

```json
{
  "id": 3,
  "possible_names": ["v0", "update", "get_image", "async_update", "capture"],
  "name_confidence": 0.1,
  "paths": [
    {"note": "fetches and returns",
     "ops": [
       {"kind": "CALL", "callee": "f0", "args": ["v0"]},
       {"kind": "ASSIGN", "target": "v1", "args": ["v2"]},
       {"kind": "BRANCH_TRUE", "operator": "Is", "args": ["v1", "NONE"]},
       {"kind": "RETURN", "args": ["NONE"]}
     ]},
    {"note": "has data",
     "ops": [
       {"kind": "CALL", "callee": "f0", "args": ["v0"]},
       {"kind": "ASSIGN", "target": "v1", "args": ["v2"]},
       {"kind": "BRANCH_FALSE", "operator": "Is", "args": ["v1", "NONE"]},
       {"kind": "RETURN", "args": ["v1"]}
     ]}
  ]
}
```

*Why:* the report says almost nothing, so `name_confidence` is 0.1 and nearly
everything is a slot. That is the correct answer here — the structure is still
worth describing (fetch, check for nothing, return) even when no name can be
guessed, and low confidence tells the ranker to trust that structure over the
names.

---

Now produce the JSON array for the reports below.

# ======== THE 20 REAL REPORTS — ANSWER THESE ========

Twenty reports, ids 0 to 19. Return a JSON array of exactly 20 objects, one
per id, in order. Nothing else.

**id 0** — the bots refuse to bring their last token home. they just circle the board forever and the game never ends

**id 1** — captures don't register on one particular square near the start of the loop. the other piece just sits there

**id 2** — a piece that just came out of the yard won't move at all until i move something else first

**id 3** — rolling a six does nothing but rolling anything else lets me out of base?? it's backwards

**id 4** — got penalised for three sixes in a row when i literally rolled 2, 3, 4. the streak rule is counting the wrong rolls

**id 5** — everyone gets a free extra turn unless they roll a six. inverted

**id 6** — it crashes the moment the game finishes, right as the last automated turn happens

**id 7** — picked 2 humans and 2 bots in the menu and ended up with 3 humans and 1 bot

**id 8** — clicking anywhere in the window counts as a move now, even empty space

**id 9** — crashes with an index error on basically any input file

**id 10** — it just hangs forever with no output, have to kill it from task manager

**id 11** — using a word that's a keyword in another language as a variable name errors out now. it used to be allowed

**id 12** — output comes out with mangled nesting -- blocks inside blocks that i never wrote

**id 13** — crashes right at the end of every file it reads

**id 14** — the autofix pass skips the very first line of the file

**id 15** — circular imports aren't being caught anymore, it just builds them in a random order

**id 16** — every variable comes out as int in the generated code no matter what type i declared

**id 17** — can't pick the first model in the settings list, it says invalid

**id 18** — inheritance is ignored -- my derived types come out with none of the parent's stuff

**id 19** — it always uses the wrong api provider no matter what the config says
