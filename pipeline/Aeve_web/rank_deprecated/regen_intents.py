"""regen_intents -- drive the fast tier over the dataset and REFUSE bad flows.

WHAT WENT WRONG LAST TIME

`extract_massive_intents.py` scraped the last MODEL message out of an editor
transcript, split on ```json, and wrote whatever it found. What it found was a
placeholder: all 345 entries came out as `def process(x): return x`. Nothing
checked, so the structural layer was fed one constant for the entire run and
every Hit@k in the README measured lexical matching with noise on top.

Three things here make that specific failure impossible:

  THE MODEL CANNOT RETURN PROSE.  `tool_choice` forces `submit_flow`, and the
  schema's enums are enforced by the provider before the reply reaches us.

  EVERY REPLY IS VALIDATED, AND THE COMPLAINT GOES BACK.  A flow that fails
  `validate_flow` is retried with the validator's message appended to the
  prompt -- so the model is told "you used a BRANCH but gave only one path"
  rather than being asked the identical question again.

  THE CORPUS IS CHECKED AS A WHOLE.  Individually valid flows that are all the
  same shape are still a stuck generator, and `assert_corpus_sane` fails the
  run. That is the check that was missing.

A case that never produces a valid flow is a hard failure. It is not written
with a default, because a default is what got us here.

    python regen_intents.py --cases swebench/cases.json \\
        --symptoms swebench/symptoms.json --model <fast tier> --out intents.json

    # or, if you generate replies elsewhere (a subagent, a transcript):
    python regen_intents.py --validate-only replies.json --cases ... --out intents.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import flow_schema as FS                                      # noqa: E402
from errors import FlowError, RankError, require              # noqa: E402

try:
    import litellm
except Exception:                                             # noqa: BLE001
    litellm = None


def _load(path):
    """Read JSON that may be wrapped in prose or ``` fences.

    A subagent reply is pasted by hand, so it arrives with a markdown fence, a
    "Here you go:" line, or a trailing remark about as often as it arrives
    clean. `json.load` fails on all three with `Expecting value: line 1
    column 1`, which says nothing about what to fix. This finds the outermost
    JSON array or object and reports what it had to strip.
    """
    raw = open(path, encoding="utf-8").read()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    body = raw
    if "```" in body:
        parts = body.split("```")
        # fenced blocks are the odd-numbered segments; take the first that parses
        for seg in parts[1::2]:
            seg = seg.split("\n", 1)[1] if seg[:20].strip().lower().startswith(
                "json") else seg
            try:
                obj = json.loads(seg.strip())
                print(f"  (stripped a ``` fence from {os.path.basename(path)})")
                return obj
            except json.JSONDecodeError:
                continue
    a, b = body.find("["), body.rfind("]")
    if a >= 0 and b > a:
        try:
            obj = json.loads(body[a:b + 1])
            print(f"  (stripped {a} leading and {len(body) - b - 1} trailing "
                  f"character(s) of prose from {os.path.basename(path)})")
            return obj
        except json.JSONDecodeError as ex:
            raise RankError(
                f"{path}: found a JSON array but it does not parse -- {ex}.\n"
                f"  The commonest cause is a batch that was truncated by the "
                f"model's output limit.\n  Check the end of the file: if the "
                f"last object is cut off, re-run that batch smaller.")
    raise RankError(
        f"{path}: no JSON array found. The reply should be a bare JSON list of "
        f"20 objects.\n  If the model wrote prose around it, that is fine -- "
        f"but there must be a `[ ... ]` in there somewhere.")


def _symptom_list(obj):
    if isinstance(obj, dict):
        obj = obj.get("cases", obj)
    return [x.get("symptom", "") if isinstance(x, dict) else str(x) for x in obj]


async def ask_one(model, symptom, retries, timeout, sem, idx, verbose=True):
    """One case. Returns (idx, flow, attempts, error_or_None)."""
    tool = FS.tool_spec()
    messages = [{"role": "system", "content": FS.SYSTEM},
                {"role": "user", "content": f"BUG REPORT\n{symptom}"}]
    last = ""
    for attempt in range(1, retries + 2):
        async with sem:
            try:
                resp = await asyncio.wait_for(litellm.acompletion(
                    model=model, messages=messages, tools=[tool],
                    tool_choice={"type": "function",
                                 "function": {"name": "submit_flow"}},
                    max_tokens=1200), timeout=timeout)
            except Exception as ex:                           # noqa: BLE001
                last = f"the call failed: {type(ex).__name__}: {ex}"
                continue
        msg = resp.choices[0].message
        calls = getattr(msg, "tool_calls", None)
        if not calls:
            last = "no tool call in the reply"
            continue
        try:
            raw = json.loads(calls[0].function.arguments)
        except Exception as ex:                               # noqa: BLE001
            last = f"the tool arguments are not JSON: {ex}"
            continue
        try:
            return idx, FS.validate_flow(raw, idx), attempt, None
        except FlowError as ex:
            last = ex.hint
            # HAND THE COMPLAINT BACK. Re-asking the same question gets the
            # same answer; telling the model what was wrong with its last one
            # is the only reason a retry is worth paying for.
            messages = messages[:2] + [
                {"role": "assistant", "content":
                    f"(previous submit_flow attempt: "
                    f"{json.dumps(raw)[:1200]})"},
                {"role": "user", "content":
                    f"That submission was rejected: {ex.hint}\n"
                    f"Call submit_flow again, fixing exactly that."}]
        if verbose:
            print(f"    case {idx}: attempt {attempt} rejected -- {last[:90]}",
                  flush=True)
    return idx, None, retries + 1, last


async def generate(cases, symptoms, model, out, retries, concurrency, timeout):
    if litellm is None:
        raise RankError("litellm is not importable, so no model can be called. "
                        "Generate the replies elsewhere and use "
                        "--validate-only.")
    sem = asyncio.Semaphore(concurrency)
    tasks = [ask_one(model, symptoms[i] if i < len(symptoms) else "",
                     retries, timeout, sem, i)
             for i in range(len(cases))]
    flows, failures = {}, []
    t0 = time.perf_counter()
    done = 0
    for coro in asyncio.as_completed(tasks):
        idx, flow, attempts, err = await coro
        done += 1
        if flow is None:
            failures.append((idx, err))
        else:
            flow["id"] = idx
            flows[idx] = flow
        if done % 10 == 0 or done == len(tasks):
            el = time.perf_counter() - t0
            print(f"  [{done}/{len(tasks)}] ok {len(flows)}  failed "
                  f"{len(failures)}  {el:.0f}s", flush=True)
    return flows, failures


def report(flows, failures, n, out, strict=True):
    print(f"\n{'=' * 72}")
    if failures:
        print(f"  {len(failures)} case(s) produced NO valid flow after every "
              f"retry:")
        for idx, err in failures[:10]:
            print(f"    case {idx}: {str(err)[:100]}")
        if strict:
            raise RankError(
                f"{len(failures)}/{n} cases have no usable flow. Nothing is "
                f"written.\n"
                f"  A missing flow written as a default is exactly how 345 "
                f"identical stubs got into\n"
                f"  dataset_all_intents.json. Fix the model, the prompt or the "
                f"timeout and re-run,\n"
                f"  or pass --allow-missing N if you accept losing those cases "
                f"(they will be\n"
                f"  recorded as having no structural guess, not given a fake "
                f"one).")

    stats = FS.assert_corpus_sane(flows)
    print(f"  {stats['n']} flows, {stats['distinct']} distinct structures "
          f"({100 * stats['distinct'] / max(1, stats['n']):.0f}% unique)")
    print(f"  paths per flow: median {stats['median_paths']}, "
          f"{stats['single_path']} flow(s) with only one path")
    kinds = {}
    for f in flows.values():
        for p in f["paths"]:
            for op in p["ops"]:
                kinds[op["kind"]] = kinds.get(op["kind"], 0) + 1
    print("  operation kinds used: "
          + ", ".join(f"{k}={v}" for k, v in sorted(kinds.items(),
                                                    key=lambda kv: -kv[1])))
    if set(kinds) <= {"RETURN"}:
        raise RankError("every operation is a RETURN -- this is the stub "
                        "again. Nothing is written.")

    payload = [flows[i] for i in sorted(flows)]
    json.dump(payload, open(out, "w", encoding="utf-8"), indent=1)
    print(f"\n  wrote {out}  ({len(payload)} flows)")
    if failures:
        print(f"  {len(failures)} case(s) have NO flow and are omitted; "
              f"features.py will\n  refuse to build unless you pass "
              f"--allow-missing-intents.")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--cases", default="")
    ap.add_argument("--symptoms", default="")
    ap.add_argument("--model", default="", help="the FAST tier; from config if "
                                                "left empty")
    ap.add_argument("--out", default="intents.json")
    ap.add_argument("--retries", type=int, default=2)
    ap.add_argument("--concurrency", type=int, default=8)
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--allow-missing", type=int, default=0,
                    help="tolerate this many cases with no valid flow")
    ap.add_argument("--validate-only", default="",
                    help="a JSON list of replies produced elsewhere; validate "
                         "and normalise them instead of calling a model")
    ap.add_argument("--print-prompt", action="store_true",
                    help="print the system prompt and tool schema, and stop")
    a = ap.parse_args()

    if a.print_prompt:
        print(FS.SYSTEM)
        print("\n--- tool schema ---")
        print(json.dumps(FS.tool_spec(), indent=1))
        return 0

    require(a.cases, "--cases is required (unless --print-prompt)", RankError)
    cases = _load(a.cases)
    cases = cases.get("cases", cases) if isinstance(cases, dict) else cases
    symptoms = _symptom_list(_load(a.symptoms)) if a.symptoms else [
        c.get("symptom", "") for c in cases]
    n = len(cases)
    print(f"  {n} cases")

    if a.validate_only:
        raw = _load(a.validate_only)
        if isinstance(raw, dict):
            raw = [dict(v, id=int(k)) for k, v in raw.items()]
        flows, failures = {}, []
        for i, obj in enumerate(raw):
            idx = int(obj.get("id", i))
            try:
                f = FS.validate_flow(obj, idx)
                f["id"] = idx
                flows[idx] = f
            except FlowError as ex:
                failures.append((idx, ex.hint))
        report(flows, failures, n, a.out, strict=len(failures) > a.allow_missing)
        return 0

    model = a.model
    if not model:
        try:
            from config import DEFAULT_CONFIG as C
            model = getattr(C, "router_model", "") or getattr(
                C, "thinking_model", "")
        except Exception:                                     # noqa: BLE001
            model = ""
    if not model:
        raise RankError("no model given and none found in config -- pass "
                        "--model, or use --validate-only")
    print(f"  model: {model}   concurrency {a.concurrency}   "
          f"retries {a.retries}")

    flows, failures = asyncio.run(
        generate(cases, symptoms, model, a.out, a.retries, a.concurrency,
                 a.timeout))
    report(flows, failures, n, a.out, strict=len(failures) > a.allow_missing)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RankError as ex:
        print(f"\nFAILED: {ex}", file=sys.stderr)
        sys.exit(2)
