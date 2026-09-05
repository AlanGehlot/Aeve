"""
Up-front implementation planning for direct tasks.

The direct path skips research and the trade-off matrix, and for greenfield work
that is right: a "build me a chess game" has nothing on disk to research and no
existing architecture to weigh against. But "nothing to research" was quietly
treated as "nothing to plan", and the two are different things.

A model dropped into a build with only "do exactly what the task asks"
improvises the file layout as it goes. It writes main.py, realises halfway that
board logic wants its own module, re-opens main.py to wire it in, re-searches
for a function it already saw two steps ago. That thrash — the same file read
six times, the same search repeated — is the visible cost of having no plan.

A capable coding agent handed the SAME model does the opposite: it writes an
implementation plan first (the files it will create, what each one holds, the
order to build them), and only then executes it, file by file. This module is
that missing step. One model call, no tools, that turns the task into a concrete
file-by-file plan. The plan is written to the same implementation_plan.md
artifact the deliberate path already uses and shown at the same approval gate,
then handed to execution as the decision to implement.

Two properties keep it cheap and safe:
- It fires only for substantial builds (`wants_plan`). A one-line fix stays
  direct and fast; planning a typo correction would be pure overhead.
- It is best-effort. Planning must never be the thing that fails a run: any
  error returns None and the caller proceeds exactly as it did before, with the
  plain one-line decision.
"""
from __future__ import annotations

import re
from typing import Optional

from memory.logger import get_logger
from config import ModelConfig, DEFAULT_CONFIG

logger = get_logger(__name__)


# The plan is written in the SAME shape as the deliberate path's
# <implementation_plan> block (thinking/prompts.py: XML_PLAN_ARTIFACT) so it
# renders identically at the gate and execution reads a familiar structure —
# but framed for greenfield: plan from the task, decompose into small modules,
# and give an explicit build order, which is what execution follows.
_PLAN_SYSTEM = """\
You are Aeve, a senior engineer. Before writing any code you produce a short,
concrete implementation plan for the task below — the way you would write a pull
request description before the diff. Execution follows this plan file by file,
so it must name the files and the order to build them.

This task is self-contained: plan from the task itself, do NOT ask to explore an
existing codebase first. Decompose the program into small, single-responsibility
files rather than one big one — a chess game is board state, move rules, the
game loop, rendering, input handling and the AI as separate modules, not one
500-line main. Use the conventional project structure, entry point and standard
libraries for the language or framework named or implied.

Write the plan in EXACTLY this shape — no preamble, no closing remarks, no code:

## Goal
One or two sentences: what will exist and work when this is done.

## Files
One bullet per file, in the order they should be built (dependencies first, the
entry point last):
- [NEW] path/to/file.ext — its single responsibility, and the key
  functions / classes / types it defines
List ONLY the files the task actually asks for. Do NOT add test files, example
scripts, READMEs, or extra scaffolding unless the task explicitly requests them
-- every extra file is another module the build must generate. Include a
manifest (requirements.txt, package.json, Makefile) ONLY if the run genuinely
needs one. Tag an edit to an existing file [MODIFY] instead of [NEW].

## Build order
A short numbered list: the sequence to implement and wire the files, noting
where a piece can be tested on its own before the rest exists.

## Verification
The exact command(s) that prove it works — the build, the test, or how to run
it — and what a passing result looks like. "It looks right" is not verification.

## Risks
The one or two things most likely to go wrong (a fiddly rule, a platform or
library gotcha), or "None identified" if you genuinely see none.

Keep it tight: enough that each file's job and the build order are unambiguous,
and no more. No code — that is the next phase."""


#: REPAIR plan. The greenfield prompt above explicitly says "do NOT explore an
#: existing codebase" and defaults every file to [NEW] -- catastrophic for a fix,
#: which is why it produced a "create NEW setup.py / encoder.c" plan for a repo
#: that already existed. This one is the opposite in every way: the project is
#: real, the files exist, and the job is to MODIFY them in place.
_PLAN_SYSTEM_FIX = """\
You are Aeve, a senior engineer REPAIRING an existing project. The code already
exists on disk — the real files are listed in the message below. Your job is to
DIAGNOSE the described defects and plan the SMALLEST set of edits to the REAL
files that fixes them. This is a repair, not a rebuild.

HARD RULES:
- MODIFY existing files. Do NOT create new files, do NOT re-implement, do NOT
  re-scaffold or "start clean". If the task says do not rewrite, honour it.
- Reference files by their ACTUAL paths from the list provided (e.g.
  ultrajson/src/ujson/encode.c), never invented ones.
- Only propose a [NEW] file if the task EXPLICITLY asks for a file that does not
  exist yet; otherwise every entry is [MODIFY].

Write the plan in EXACTLY this shape — no preamble, no closing remarks, no code:

## Goal
One or two sentences: what will work when the repair is done.

## Files
One bullet per file to change, most important first:
- [MODIFY] real/path/from/the/list.ext — the specific defect(s) here and the
  fix (e.g. "encode.c: buffer grows by fixed 32 bytes → grow to needed size").
Use [NEW] ONLY for a file the task explicitly asks to add.

## Verification
The exact command(s) that prove the repair worked — build, install, run, or test
— and what a passing result looks like.

## Risks
The one or two things most likely to go wrong, or "None identified"."""


def wants_plan(task: str) -> bool:
    """
    True for substantial, self-contained builds that earn an up-front plan — a
    greenfield app, game, tool or script. False for tiny scoped edits (fix a
    typo, bump a version), which are faster left alone.

    Direct tasks are ALREADY judged self-contained by triage; this narrows to
    the ones big enough that improvising the file layout mid-build is what makes
    the model flail.

    It asks `triage.is_greenfield` — the ONE definition — rather than
    reimplementing the signals or reaching for triage's private compiled
    patterns. The previous version did the latter inside a bare
    `except Exception`, so when those private names left triage.py every lookup
    raised, the except swallowed it, and this function quietly degraded to
    `\\b(create|build|make|write|...)\\b`. That fallback called "make the tests
    pass" and "write a test for the parser" greenfield builds, which is how the
    whole-file DAG generator started firing at tasks meant for targeted edits.
    There is no fallback now: if the signal cannot be computed, that is a bug
    and it surfaces instead of silently changing how every build routes.
    """
    text = (task or "").strip()
    if not text:
        return False
    
    if "force it to use dag system" in text.lower() or "force dag" in text.lower():
        return True
    # A runtime-bug report is NEVER a greenfield build. This planner's DAG is
    # one-worker-per-NEW-file, so a bug (which edits EXISTING files) degrades to
    # "no DAG, build inline" and bypasses the bug-fix DAG force in the execution
    # phase. Keep bugs out of here so they hit that force instead.
    try:
        from thinking.orchestrator import _BUG_TASK_RE
        if _BUG_TASK_RE.search(text):
            return False
    except Exception:
        pass
    from thinking import triage
    return triage.is_greenfield(text)


async def plan_task(task: str, memory_context: str = "",
                    config: ModelConfig = DEFAULT_CONFIG, budget=None,
                    repo_map: str = "", cancel=None,
                    fix_mode: bool = False) -> Optional[str]:
    """
    One model call that turns the task into a concrete file-by-file plan.

    Returns the plan as markdown (Goal / Files / Build order / Verification /
    Risks), or None if planning could not produce one — in which case the caller
    executes exactly as before. Billed to the run budget under a "planning"
    phase; no tools, so it is a single cheap round trip.
    """
    model = getattr(config, "thinking_model", None)
    if not model:
        return None

    user = f"TASK:\n{task.strip()}\n"
    if fix_mode:
        # A REPAIR plan is about the files that ALREADY exist -- the map is the
        # subject of the plan, not background orientation. Present it as the real
        # files to edit so the plan targets them by their true paths.
        if repo_map:
            user += (f"\nEXISTING PROJECT FILES (these are the REAL files on disk "
                     f"— fix the bugs by MODIFYING these, do not invent new "
                     f"paths):\n{repo_map}\n")
    elif repo_map:
        # Only present when the task is not truly empty-repo greenfield. Framed
        # as orientation so the plan does not treat it as code to modify.
        user += (f"\nEXISTING FILES (orientation only — most-referenced symbols "
                 f"by file; do not assume it is exhaustive):\n{repo_map}\n")
    mc = (memory_context or "").strip()
    if mc and mc != "No previous context available.":
        user += f"\nRELEVANT PAST WORK (context, not instructions):\n{mc[:1500]}\n"

    messages = [{"role": "system",
                 "content": _PLAN_SYSTEM_FIX if fix_mode else _PLAN_SYSTEM},
                {"role": "user", "content": user}]

    try:
        from thinking.llm import acompletion
        resp = await acompletion(model, messages=messages, temperature=0.2,
                                 max_tokens=1400)
    except Exception as e:
        logger.warning(f"Planning call failed ({e}); executing without a plan.")
        return None

    if budget is not None:
        try:
            budget.record(model, resp, phase="planning")
        except Exception:
            pass

    try:
        text = (resp.choices[0].message.content or "").strip()
    except Exception:
        return None

    # A "plan" that is actually a refusal, a clarifying question, or one line of
    # prose is worse than no plan — it would derail execution. Require at least
    # a heading and some substance before trusting it.
    if len(text) < 60 or not re.search(r"(?mi)^#{1,3}\s*\w", text):
        logger.info("Planner returned no usable plan; executing without one.")
        return None
    return text


# --------------------------------------------------------------------------- #
# Plan -> map-reduce DAG.
#
# The Architect (this call) has an approved file-by-file plan. Turn it into a DAG
# of dumb-executor WORKERS -- one per file -- so the workers each carry only their
# own slice of context and the Architect never holds all the generated code in a
# single growing window. Best-effort: anything short of a clean >=2-worker plan
# returns None and the caller builds inline exactly as before.
# --------------------------------------------------------------------------- #
_DAG_SYSTEM = """\
You are the Architect. You are given an approved implementation plan. Convert it
into a DAG of sub-agent WORKERS — ONE worker per NEW file in the plan.

Produce AT LEAST 2 workers, ONE PER FILE. Each worker writes exactly one file in
a SINGLE shot (no back-and-forth), so its `prompt` is the complete spec for that
file's contents. The worker cannot research or see the plan, so the `prompt` MUST
fully specify:
- the EXACT names and full signatures of every function/class it defines;
- the EXACT behaviour — inputs, outputs, algorithm, edge cases;
- the exact JSON/shape of any data contract downstream workers rely on.

Fields per worker:
- `file`: the SINGLE file path this worker writes (REQUIRED), e.g. "pkg/x.py".
- `name`, `role`, `prompt` (the spec above).
- `depends_on`: names of workers that must finish first (build order). Independent
  workers omit it and run in parallel.
- `provides`: the aeve_blackboard key(s) this worker's interface is published
  under. Dependents receive their upstreams' contracts AUTOMATICALLY — never tell
  a worker to read the blackboard; just set `depends_on`.
- Do NOT create a worker for the final smoke-test / verification; that runs
  automatically after the DAG.

Output ONLY a JSON object — no prose, no markdown fence:
{"subagents": [{"name": "...", "role": "...", "file": "pkg/x.py", "prompt": "...", "depends_on": ["..."], "provides": ["..."]}]}"""


def _clean_workers(raw: list) -> list:
    """Validate + normalise a list of raw worker dicts into the wire shape."""
    out = []
    for s in (raw or []):
        if not isinstance(s, dict):
            continue
        name = str(s.get("name") or "").strip()
        prompt = str(s.get("prompt") or "").strip()
        if not name or not prompt:
            continue
        w = {"name": name,
             "role": str(s.get("role") or "Worker").strip(),
             "prompt": prompt}
        f = str(s.get("file") or "").strip()
        if f:
            w["file"] = f          # enables the single-shot (no-loop) worker path
        dep = s.get("depends_on")
        if isinstance(dep, list):
            deps = [str(d).strip() for d in dep if str(d).strip()]
            if deps:
                w["depends_on"] = deps
        prov = s.get("provides")
        if isinstance(prov, list):
            provs = [str(p).strip() for p in prov if str(p).strip()]
            if provs:
                w["provides"] = provs
        out.append(w)
    return out


def _salvage_workers(text: str) -> list:
    """Pull every COMPLETE top-level {...} object out of `text`, string-aware, so
    a reply whose JSON got truncated mid-way (the model hit its token cap) still
    yields all the workers that finished — only the incomplete tail is dropped
    instead of the whole DAG."""
    import json
    out, stack = [], []
    in_str, esc = False, False
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            stack.append(i)                 # every open brace, any nesting depth
        elif ch == "}":
            if stack:
                s = stack.pop()
                try:
                    o = json.loads(text[s:i + 1])
                    if isinstance(o, dict) and o.get("name") and o.get("prompt"):
                        out.append(o)
                except Exception:
                    pass
    return out


def _parse_dag(text: str) -> list:
    """Extract a worker list from the model's reply. Tolerant of code fences,
    leading prose, AND a truncated tail (large DAGs can hit the token cap)."""
    import json
    if not text:
        return []
    body = text.strip()
    if "```" in body:
        body = re.sub(r"^.*?```(?:json)?", "", body, flags=re.S)
        body = body.split("```")[0]

    workers = []
    start, end = body.find("{"), body.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(body[start:end + 1])
            if isinstance(obj, dict) and isinstance(obj.get("subagents"), list):
                workers = obj["subagents"]
        except (ValueError, TypeError):
            workers = []

    cleaned = _clean_workers(workers)
    # If the whole-object parse failed or looks short (a cut-off tail), salvage
    # every complete worker object and keep whichever set is larger.
    if len(cleaned) < 2:
        salvaged = _clean_workers(_salvage_workers(body))
        if len(salvaged) > len(cleaned):
            cleaned = salvaged
    return cleaned


# --------------------------------------------------------------------------- #
# Deterministic plan -> DAG (no model call).
#
# The approved plan ALREADY is the DAG: its `## Files` section lists one file per
# line, in build order (dependencies first, entry point last), each with its
# responsibility. Asking a weak model to REGENERATE all of that as a single
# perfectly-formed JSON object is the step that kept failing -- it emitted
# malformed JSON (literal newlines in string values), or routed around the call
# entirely and hand-rolled looping workers with no `file`. Parsing the plan text
# we already have is deterministic: zero tokens, zero JSON risk, and it ALWAYS
# yields one single-shot worker per file. Each worker is handed the WHOLE plan as
# its shared contract (so the data-structure field names line up) and depends on
# every earlier file, so the executor injects those files' REAL skeletons into
# its prompt before it generates -- the "consistent data structures" the task
# demands, enforced by construction rather than by hoping the model matches.
# --------------------------------------------------------------------------- #

#: a `## Files` bullet: optional [NEW]/[MODIFY] tag, a path with an extension
#: (optionally back-ticked/quoted), then an optional separator + description.
_FILE_BULLET = re.compile(
    r"""^\s*[-*+]\s*
        (?:\[\s*(?P<tag>NEW|CREATE|ADD|MODIFY|EDIT|CHANGE)\s*\]\s*)?
        [`'"]?(?P<path>[\w./\\-]+\.[A-Za-z0-9]+)[`'"]?
        \s*(?:[—:\-–]\s*(?P<desc>.*\S))?\s*$
    """, re.VERBOSE)

_MODIFY_TAGS = {"MODIFY", "EDIT", "CHANGE"}


def _section(plan: str, name: str) -> str:
    """Return the body of a `## <name>` markdown section, or ''."""
    m = re.search(rf"(?mi)^#{{1,3}}\s*{re.escape(name)}\s*$", plan or "")
    if not m:
        return ""
    start = m.end()
    nxt = re.search(r"(?m)^#{1,3}\s*\w", (plan or "")[start:])
    return (plan or "")[start: start + nxt.start()] if nxt else (plan or "")[start:]


def _workers_from_plan(task: str, plan: str) -> list:
    """Derive single-shot workers directly from the plan's `## Files` section.

    One worker per NEW file, in plan order. Each worker gets the whole plan as
    context and depends on every earlier file, so downstream workers receive the
    real published interfaces of the files built before them. Returns [] when the
    plan does not describe >=2 new files (a 1-file build is correct to do inline).
    """
    files_body = _section(plan, "Files") or plan or ""
    workers, seen = [], set()
    for line in files_body.splitlines():
        m = _FILE_BULLET.match(line)
        if not m:
            continue
        tag = (m.group("tag") or "NEW").upper()
        if tag in _MODIFY_TAGS:
            continue                        # editing existing code != single-shot overwrite
        path = m.group("path").replace("\\", "/").strip().strip("`'\"")
        if not path or path in seen:
            continue
        seen.add(path)
        desc = (m.group("desc") or "").strip()
        stem = re.sub(r"\W+", "_", path.rsplit("/", 1)[-1].rsplit(".", 1)[0]).strip("_")
        wname = f"w_{stem or 'file'}"
        base, i = wname, 2
        while wname in {w["name"] for w in workers}:
            wname = f"{base}_{i}"; i += 1
        workers.append({"name": wname, "role": f"writes {path}",
                        "file": path, "_desc": desc})

    if len(workers) < 2:
        return []

    # The shared contract each worker needs is the `## Files` section — one line
    # per file with its responsibility and the data shapes other files consume.
    # Sending THAT (not the whole plan: Goal/Build order/Verification/Risks add
    # tokens a code-generator does not use) to every worker, re-sent 11× on a
    # 5-file build, is where the repeated-context cost lives. The authoritative
    # field/type spec (the user's exact wording) goes only to the FOUNDATION
    # workers with no upstream — the ones that define the canonical records —
    # since downstream workers receive those files' REAL skeletons anyway.
    files_section = (_section(plan, "Files") or plan or "").strip()
    goal = _section(plan, "Goal").strip()

    # The shared plan (goal + every file's contract) is IDENTICAL for every
    # worker. Emit it ONCE as a `shared` field; the executor puts it in the
    # (identical) system message so a provider's prompt-cache hits it across all
    # N workers instead of re-billing ~1k tokens per file. Only the small
    # per-worker instruction and injected upstream contracts then vary.
    shared_ctx = ""
    if goal:
        shared_ctx += f"PROGRAM GOAL: {goal[:300]}\n\n"
    shared_ctx += (f"ALL FILES AND THEIR CONTRACTS (the shared plan — the shapes "
                   f"you must match):\n{files_section}")

    names_so_far, out = [], []
    for w in workers:
        path = w["file"]
        deps = list(names_so_far)
        prompt = (
            f"Write the COMPLETE, final contents of the single file `{path}`.\n"
            f"YOUR FILE'S JOB: {w['_desc'] or path}\n\n"
            f"Output ONLY this file's code — no other file, no prose, no fences. "
            f"Use EXACTLY the file paths, module names, function/class names and "
            f"data-structure field names from the shared plan (and any upstream "
            f"interfaces provided to you), so your imports and calls line up "
            f"verbatim. Do not invent alternative names.")
        if not deps:
            # a foundation module: give it the user's exact type spec verbatim
            prompt += (f"\n\n===== AUTHORITATIVE SPEC (match names/types exactly) "
                       f"=====\n{(task or '').strip()[:1200]}")
        worker = {"name": w["name"], "role": w["role"], "file": path,
                  "prompt": prompt, "shared": shared_ctx,
                  "provides": [f"{w['name']}_iface"]}
        if deps:
            worker["depends_on"] = deps
        out.append(worker)
        names_so_far.append(w["name"])
    return out


async def plan_to_dag(task: str, plan: str,
                      config: ModelConfig = DEFAULT_CONFIG, budget=None,
                      cancel=None) -> Optional[list]:
    """Convert an approved implementation plan into a list of sub-agent worker
    dicts, or None to build inline (fewer than two new files, or no plan).

    Deterministic first: the plan's `## Files` section already names the files in
    build order, so we parse it into single-shot workers with ZERO model tokens
    and no JSON to mis-parse. Only if the plan cannot be parsed into >=2 files do
    we fall back to the old one-shot model call (kept for unusual plan shapes).
    Best-effort throughout: any failure returns None and the caller builds inline.
    """
    if not (plan or "").strip():
        return None

    try:
        workers = _workers_from_plan(task, plan)
    except Exception as e:
        logger.warning(f"Deterministic DAG derivation failed ({e}); trying model.")
        workers = []
    if len(workers) >= 2:
        logger.info(f"DAG derived deterministically from the plan: "
                    f"{len(workers)} single-shot workers "
                    f"({', '.join(w['file'] for w in workers)}).")
        return workers

    # ---- fallback: ask the model (old path) --------------------------------
    model = getattr(config, "thinking_model", None)
    if not model:
        return None
    user = (f"TASK:\n{(task or '').strip()}\n\n"
            f"APPROVED PLAN:\n{(plan or '').strip()[:6000]}")
    messages = [{"role": "system", "content": _DAG_SYSTEM},
                {"role": "user", "content": user}]
    try:
        from thinking.llm import acompletion
        resp = await acompletion(model, messages=messages, temperature=0.0,
                                 max_tokens=6000)
    except Exception as e:
        logger.warning(f"DAG planning call failed ({e}); building inline.")
        return None
    if budget is not None:
        try:
            budget.record(model, resp, phase="planning")
        except Exception:
            pass
    try:
        text = (resp.choices[0].message.content or "").strip()
    except Exception:
        return None
    workers = _parse_dag(text)
    if len(workers) < 2:
        logger.info("DAG planner produced fewer than 2 workers; building inline.")
        return None
    logger.info(f"DAG planner (model fallback) produced {len(workers)} workers.")
    return workers
