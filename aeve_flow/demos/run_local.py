"""
SIMULATION — is the idea good, on a REAL buggy file?

Target:  examples/binary_search_buggy.py  (real code: keon/algorithms, MIT,
         commit e46c1a5, with ONE seeded off-by-one — see examples/GROUND_TRUTH.md)
Big model: played by Claude — see examples/intent_binsearch.json (values decided
         from knowledge of binary search, NOT copied from the buggy code).

Pipeline exercised:
    parse -> hierarchical CPG -> overlap(intent) -> localize divergence
          -> DETERMINISTIC safe value-fix (no model) -> re-parse + runtime oracle
          -> [optional] ask the 1.5B to write the SAME fix, and gate it strictly

Strictness (enforced, not optional):
  * every edit is span-precise and only kept if the file still parses and its
    structure is unchanged (safe_edit.safe_apply);
  * the 1.5B's output is run through that SAME gate — never blindly applied;
  * nothing is written to your real files: fixes live in memory / temp copies.

Run:  python run_local.py           (deterministic path always runs)
      (with `ollama serve` + `ollama pull qwen2.5-coder:1.5b` and `pip install
       httpx`, the 1.5B comparison also runs)
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(HERE, "examples"))

from aeve_flow.cpg import build_cpg, outline
from aeve_flow.intent import load_intent
from aeve_flow.overlap import overlap, OK, VALUE_DIVERGENCE, MISSING, UNCHECKABLE
from aeve_flow.safe_edit import corrected_text_for, safe_apply
from test_ground_truth import load_binary_search, check_binary_search

MODEL = "qwen2.5-coder:1.5b"
BUGGY = os.path.join(HERE, "examples", "binary_search_buggy.py")
INTENT = os.path.join(HERE, "examples", "intent_binsearch.json")


def rule(t):
    print("\n" + "=" * 72 + f"\n{t}\n" + "=" * 72)


def oracle(source: str):
    """Run the runtime ground-truth test on a source string (via a temp copy)."""
    p = os.path.join(tempfile.mkdtemp(), "under_test.py")
    open(p, "w").write(source)
    return check_binary_search(load_binary_search(p))


def _clean_snippet(text: str) -> str:
    """Light unwrap of a model reply: strip code fences + whitespace. Deliberately
    does NOT repair content — the safe-edit gate is what judges correctness."""
    t = text.strip()
    if t.startswith("```"):
        t = t.split("```", 2)[1] if t.count("```") >= 2 else t.strip("`")
        if "\n" in t:
            t = t.split("\n", 1)[1] if t.split("\n", 1)[0].strip() in ("python", "py", "") else t
    return t.strip().strip("`").strip()


def ask_1p5b_for_fix(node, func_src: str, instruction: str):
    """Optional: give the 1.5B full context and ask for ONLY the corrected
    condition. Returns (raw_reply, cleaned) or None if Ollama isn't reachable."""
    try:
        import httpx  # noqa: F401
        from aeve_flow.llm import OllamaClient
    except ImportError:
        return None
    client = OllamaClient(model=MODEL)
    sys_msg = ("You fix one small thing and reply with ONLY the corrected code for "
               "that one spot — no explanation, no code fence, no surrounding "
               "keywords. If it is a boolean condition, reply just like `a <= b`.")
    user = (f"Function:\n{func_src}\n\n"
            f"The condition currently written `{node.raw}` is wrong. {instruction}\n"
            f"Reply with ONLY the corrected form of `{node.raw}`.")
    try:
        raw = client._chat(sys_msg, user)
    except Exception as e:
        print("  (1.5B unreachable:", e, ")")
        return None
    return raw, _clean_snippet(raw)


def func_source(source: str, node) -> str:
    """The source of the function containing `node` (context for the 1.5B)."""
    lines = source.splitlines()
    # crude but safe: from the def line above the node back to the next dedented def
    start = node.line
    while start > 1 and not lines[start - 1].lstrip().startswith("def "):
        start -= 1
    end = node.line
    while end < len(lines) and not (end > node.line and lines[end].startswith("def ")):
        end += 1
    return "\n".join(lines[start - 1:end])


def main():
    src = open(BUGGY).read()
    intent = load_intent(INTENT)
    root = build_cpg(src)

    rule("REQUIREMENT (big model, from knowledge — not copied from the code)")
    print(intent.requirement)

    rule("STEP 1 — hierarchical graph the big model is shown (outline)")
    print(outline(root))

    rule("STEP 2 — overlap intent onto code   [" + overlap(intent, root.flatten()).summary() + "]")
    report = overlap(intent, root.flatten())
    for f in report.findings:
        print("  ", f)

    rule("STEP 3 — runtime oracle BEFORE any fix")
    ok0, detail0 = oracle(src)
    print(f"  {'PASS' if ok0 else 'FAIL'} — {detail0}")

    rule("STEP 4 — DETERMINISTIC safe fix per value divergence (no model)")
    fixed = src
    for f in report.divergences:
        if f.verdict != VALUE_DIVERGENCE:
            print(f"  {f.expectation_id}: {f.verdict} — needs generation, not a value fix; skipped here")
            continue
        node = root.find_by_path(f.path)
        new_text = corrected_text_for(f, node)
        if new_text is None:
            print(f"  {f.expectation_id}: not a deterministic value fix; skipped")
            continue
        res = safe_apply(fixed, node, new_text)
        print(f"  {f.expectation_id}: {'APPLIED' if res.applied else 'REJECTED'} — {res.reason}")
        if res.applied:
            fixed = res.new_source

    rule("STEP 5 — runtime oracle AFTER the deterministic fix")
    ok1, detail1 = oracle(fixed)
    print(f"  {'PASS' if ok1 else 'FAIL'} — {detail1}")
    verdict = "the idea worked: localized + fixed + verified, zero model" if (not ok0 and ok1) \
        else "no change" if ok0 else "fix did not restore correctness"
    print(f"  => {verdict}")

    rule("STEP 6 — [optional] same fix by the 1.5B, through the SAME strict gate")
    div = [f for f in report.divergences if f.verdict == VALUE_DIVERGENCE]
    if not div:
        print("  (no value divergence to hand to the model)")
    else:
        f = div[0]
        node = root.find_by_path(f.path)
        got = ask_1p5b_for_fix(node, func_source(src, node),
                               "The loop guard must be inclusive so a single-element interval is still searched.")
        if got is None:
            print("  skipped — Ollama/httpx not available. Deterministic path above is the result that matters.")
        else:
            raw, cleaned = got
            print(f"  1.5B raw reply : {raw.strip()[:120]!r}")
            print(f"  cleaned        : {cleaned!r}")
            res = safe_apply(src, node, cleaned)
            print(f"  strict gate    : {'ACCEPTED' if res.applied else 'REJECTED'} — {res.reason}")
            if res.applied:
                okm, detailm = oracle(res.new_source)
                print(f"  oracle on 1.5B : {'PASS' if okm else 'FAIL'} — {detailm}")
                print(f"  matches deterministic fix: {cleaned == corrected_text_for(f, node)}")
            else:
                print("  -> the gate refused it; original file untouched. This is the safety net"
                      " doing its job (a value fix never needed the model anyway).")

    rule("BOTTOM LINE")
    print("  Deterministic value-fix on a real off-by-one:",
          "WORKED" if (not ok0 and ok1) else "did not work")
    print("  The graph localized it; the fix was a pure operator swap the overlap")
    print("  already knew — so the 1.5B was not needed for it. The 1.5B's real job")
    print("  stays the MISSING/new-code case (none in this file), always gated.")


if __name__ == "__main__":
    main()
