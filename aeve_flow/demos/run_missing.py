"""
SIMULATION 2 — the MISSING / new-code case (the 1.5B's real job).

Target:  examples/notify_missing.py  (labelled fixture — register() logs but
         never notifies the user; a whole send_email call must be GENERATED).
Big model: played by Claude — see examples/intent_notify.json, and the task
         contract authored below.

Execution model (as specified):
  * the big model writes each fix as a COMPLETE task (contract + where);
  * each task is handed to the small model in its OWN fresh call — never all
    stuffed into one prompt;
  * tasks run STRICTLY IN SERIES, one at a time. A local model can't take
    concurrent generations without thrashing the machine, so there is no
    parallelism here by design.

Gate: every generated snippet goes through safe_edit.safe_insert (must parse,
adds exactly one statement, introduces no new def/class) AND then the runtime
oracle (spy on send_email). Kept only if the oracle passes; otherwise reverted.
Nothing is written to disk.

Run:  python run_missing.py       (uses the 1.5B if Ollama is up; otherwise a
      clearly-labelled MOCK generation so the plumbing is still exercised)
"""
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(HERE, "examples"))

from aeve_flow.cpg import build_cpg
from aeve_flow.intent import load_intent
from aeve_flow.overlap import overlap, MISSING
from aeve_flow.safe_edit import safe_insert
from test_notify import check_notifies

MODEL = "qwen2.5-coder:1.5b"
FIXTURE = os.path.join(HERE, "examples", "notify_missing.py")
INTENT = os.path.join(HERE, "examples", "intent_notify.json")


def rule(t):
    print("\n" + "=" * 72 + f"\n{t}\n" + "=" * 72)


# ---- the big model (Claude) authors a COMPLETE task per MISSING finding ----
def author_tasks(missing):
    tasks = []
    for f in missing:
        if f.expectation_id == "notify-user":
            tasks.append({
                "id": f.expectation_id,
                "contract": ("Notify the newly registered user by email. Call "
                             "send_email with the user's own address as the "
                             "recipient (user.email), a short subject, and a short "
                             "body. Emit EXACTLY ONE statement."),
                "anchor": {"scope": "register", "after_callee": "log_event"},
                "expect_stmts": 1,
            })
    return tasks


def find_anchor(source, scope, after_callee):
    root = build_cpg(source)
    for n in root.flatten():
        if n.kind == "call" and n.callee == after_callee and n.scope.endswith("/" + scope):
            return n
    return None


def func_source(source, node):
    lines = source.splitlines()
    start = node.line
    while start > 1 and not lines[start - 1].lstrip().startswith("def "):
        start -= 1
    end = node.line
    while end < len(lines) and not (end > node.line and lines[end].startswith("def ")):
        end += 1
    return "\n".join(lines[start - 1:end])


# ---- generators: real 1.5B (fresh call per task) or a labelled mock ----
def _clean(text):
    t = text.strip()
    if "```" in t:
        parts = t.split("```")
        t = parts[1] if len(parts) >= 2 else t
        if "\n" in t and t.split("\n", 1)[0].strip() in ("python", "py", ""):
            t = t.split("\n", 1)[1]
    return t.strip().strip("`").strip().splitlines()[0].strip() if t.strip() else ""


def gen_1p5b(contract, func_src):
    try:
        import httpx  # noqa: F401
        from aeve_flow.llm import OllamaClient
    except ImportError:
        return None
    client = OllamaClient(model=MODEL)             # fresh, stateless call per task
    sys_msg = ("You write ONE line of Python and nothing else — no explanation, "
               "no code fence, no surrounding function. Just the single statement.")
    user = (f"Function:\n{func_src}\n\nTask: {contract}\n"
            f"Reply with ONLY the one statement to insert.")
    try:
        raw = client._chat(sys_msg, user)
    except Exception as e:
        print("   (1.5B unreachable:", e, ")")
        return None
    return _clean(raw)


def gen_mock(contract):
    # deterministic stand-in so the plumbing runs with no Ollama; clearly labelled.
    return 'send_email(user.email, "Welcome", "Thanks for registering!")'


def main():
    src = open(FIXTURE).read()
    intent = load_intent(INTENT)
    report = overlap(intent, build_cpg(src).flatten())

    rule("STEP 1 — overlap: what is required but absent")
    for f in report.findings:
        print("  ", f)
    missing = [f for f in report.findings if f.verdict == MISSING]

    rule("STEP 2 — runtime oracle BEFORE")
    ok0, d0 = check_notifies(src)
    print(f"  {'PASS' if ok0 else 'FAIL'} — {d0}")

    tasks = author_tasks(missing)
    rule(f"STEP 3 — {len(tasks)} task(s), run IN SERIES (one local call at a time)")
    using_real = None
    current = src
    for k, task in enumerate(tasks, 1):
        print(f"\n  [{k}/{len(tasks)}] task {task['id']}  — new, fresh model call")
        anchor = find_anchor(current, **{"scope": task["anchor"]["scope"],
                                         "after_callee": task["anchor"]["after_callee"]})
        if anchor is None:
            print("      anchor not found; skipping")
            continue
        snippet = gen_1p5b(task["contract"], func_source(current, anchor))
        if snippet:
            using_real = True
        else:
            snippet = gen_mock(task["contract"])
            using_real = False
            print("      [MOCK generation — Ollama not reachable; plumbing only]")
        print(f"      generated: {snippet!r}")
        res = safe_insert(current, anchor, snippet, expect_stmts=task["expect_stmts"])
        if not res.applied:
            print(f"      strict gate REJECTED: {res.reason}  -> original kept")
            continue
        okg, dg = check_notifies(res.new_source)
        if okg:
            current = res.new_source
            print(f"      gate ok, oracle PASS ({dg}) -> KEPT")
        else:
            print(f"      gate ok but oracle FAIL ({dg}) -> REVERTED, original kept")

    rule("STEP 4 — runtime oracle AFTER")
    ok1, d1 = check_notifies(current)
    print(f"  {'PASS' if ok1 else 'FAIL'} — {d1}")

    rule("BOTTOM LINE")
    tag = "1.5B" if using_real else "MOCK (no Ollama)"
    if not ok0 and ok1:
        print(f"  Missing call GENERATED by {tag}, gated, and verified: the whole")
        print("  pipeline handled a new-code fix, in series, without breaking the file.")
    elif ok0:
        print("  (nothing was missing) ")
    else:
        print(f"  {tag} did not produce a passing fix — the gate/oracle caught it and")
        print("  the file was left untouched. That is the safety net working; the")
        print("  1.5B ceiling is exactly what this experiment is here to measure.")


if __name__ == "__main__":
    main()
