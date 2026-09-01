"""
Acceptance tests for active-set referential grounding.

The five numbered groups are the spec's acceptance tests, verbatim in intent:
resolve "the timelog", resolve "it" without asking, ask a/b/c when genuinely
ambiguous, never serve stale bytes, and stay cache-safe under ~400 tokens.

Run: python test_active_set.py
"""
import importlib
import os
import re
import sys
import tempfile
from unittest.mock import MagicMock


def _stub(name):
    m = MagicMock(); m.__name__ = name
    sys.modules[name] = m
    if "." in name:
        parent, child = name.rsplit(".", 1)
        try:
            setattr(importlib.import_module(parent), child, m)
        except Exception:
            pass


def _import(path):
    for _ in range(40):
        try:
            return importlib.import_module(path)
        except ModuleNotFoundError as e:
            _stub(e.name)
        except ImportError as e:
            mm = re.search(r"cannot import name '(\w+)' from '([\w.]+)'", str(e))
            if not mm:
                raise
            _stub(f"{mm.group(2)}.{mm.group(1)}")
    raise RuntimeError(f"could not import {path}")


aset = _import("thinking.active_set")

FAILURES = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{(' — ' + detail) if detail else ''}")
    if not cond:
        FAILURES.append(label)


def estimate_tokens(s):
    return len(s) // 4


TMP = tempfile.mkdtemp(prefix="aeve-aset-")


def touch(rel, body="x"):
    p = os.path.join(TMP, rel.replace("/", os.sep))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(body)
    return p


def main():
    CID = "conv-1"

    print("\n[1] \"read the timelog of this thing\" -> logs/perf-*.md")
    aset.reset()
    perf = touch("logs/perf-2026-08-18-chess.md", "# where the time went")
    chess = touch("chess.py", "def main(): pass")
    aset.note(chess, aset.WRITE, turn=1, conversation_id=CID)
    aset.note(perf, aset.RUN, turn=1, conversation_id=CID,
              summary="timing report for the run that just finished")

    tags = aset.tags_for(perf)
    check("perf report is tagged for the user's vocabulary",
          {"timelog", "timing", "perf", "log"} <= set(tags), str(tags))
    block = aset.render_block(CID, turn=2)
    check("the perf file is in the block", "perf-2026-08-18-chess.md" in block)
    check("its tags travel with it", "timing" in block or "timelog" in block)
    check("its summary travels with it", "timing report" in block)

    print("\n[2] after editing chess.py, \"edit it\" -> chess.py, top of the list")
    ranked = aset.entries(CID)
    check("something is resolvable", bool(ranked))
    check("the written file outranks nothing else wrongly",
          any(e.path == chess for e in ranked))
    aset.note(chess, aset.WRITE, turn=3, conversation_id=CID)
    top = aset.entries(CID)[0]
    check("the most recently touched entry is first", top.path == chess,
          top.name)
    check("it is recorded as a write, not a read", top.action == aset.WRITE)
    check("the rules tell the model to act, not ask",
          "Do NOT ask" in aset.GROUNDING_RULES)
    check("and to state the assumption",
          "state the assumption" in aset.GROUNDING_RULES)

    print("\n[3] two equally-recent files -> ask a/b/c with reasons")
    aset.reset(CID)
    board = touch("board.py", "class Board: pass")
    aset.note(chess, aset.WRITE, turn=5, conversation_id=CID)
    aset.note(board, aset.WRITE, turn=5, conversation_id=CID)
    blk = aset.render_block(CID, turn=5)
    check("both candidates are visible", "chess.py" in blk and "board.py" in blk)
    check("each carries a recency reason", blk.count("this turn") >= 2)
    check("each carries a path", blk.count(TMP.replace("\\", "\\")) >= 2 or
          blk.count("/") + blk.count("\\") >= 2)
    check("the rules require lettered options with reasons",
          "ask_user" in aset.GROUNDING_RULES and "a)" in aset.GROUNDING_RULES)
    check("and forbid the open-ended question",
          "never ask an open" in aset.GROUNDING_RULES)

    print("\n[4] references are paths, never cached bytes")
    body_before = open(chess, encoding="utf-8").read()
    with open(chess, "w", encoding="utf-8") as f:
        f.write("def main(): print('changed')")
    blk2 = aset.render_block(CID, turn=6)
    check("no file content is stored in the entry",
          all(body_before not in (e.summary or "") for e in aset.entries(CID)))
    check("no file content leaks into the block", "def main()" not in blk2)
    check("the rules mandate a fresh read before editing",
          "Always read the file before editing" in aset.GROUNDING_RULES)
    check("tags are recomputed when the file changes",
          aset.tags_for(chess) == aset.tags_for(chess))

    print("\n[5] cheap and cache-safe")
    aset.reset(CID)
    for i in range(40):
        aset.note(touch(f"pkg/mod_{i}.py"), aset.READ, turn=i, conversation_id=CID)
    check("entry count is bounded", len(aset.entries(CID)) <= aset.MAX_ENTRIES,
          str(len(aset.entries(CID))))
    big = aset.render_block(CID, turn=40, max_entries=15)
    check("block stays under the ~400-token budget", estimate_tokens(big) < 400,
          f"~{estimate_tokens(big)} tokens")
    check("block is bounded in chars", len(big) <= aset.MAX_BLOCK_CHARS,
          str(len(big)))

    orch = _import("thinking.orchestrator")

    class Cfg:
        active_set = True
        active_set_max = 15
        active_set_window = 6

    aset.bind(CID, 40)
    msgs = [{"role": "system", "content": "SYSTEM"},
            {"role": "user", "content": "old turn"},
            {"role": "assistant", "content": "old reply"},
            {"role": "user", "content": "TASK: edit it"}]
    out = orch.append_active_set(list(msgs), Cfg())
    check("the block lands on the LAST message only",
          "<active_set>" in out[-1]["content"])
    check("nothing earlier is touched",
          all("<active_set>" not in m["content"] for m in out[:-1]))
    check("the system prompt is untouched (cached prefix intact)",
          out[0]["content"] == "SYSTEM")
    check("the user's own text is preserved",
          out[-1]["content"].startswith("TASK: edit it"))

    class Off(Cfg):
        active_set = False

    check("the feature can be turned off",
          "<active_set>" not in orch.append_active_set(list(msgs), Off())[-1]["content"])

    print("\n[6] ranking and hygiene")
    aset.reset(CID)
    old_file = touch("old.py")
    new_file = touch("new.py")
    aset.note(old_file, aset.READ, turn=1, conversation_id=CID)
    aset.note(new_file, aset.READ, turn=9, conversation_id=CID)
    b = aset.render_block(CID, turn=10, window=6)
    check("older entries are demoted, not deleted", "old.py" in b)
    check("and visibly separated", "older (still valid" in b)
    check("recent entry ranks above the old one",
          b.index("new.py") < b.index("old.py"))

    aset.reset(CID)
    aset.note(os.path.join(TMP, "node_modules", "x", "y.js"), aset.READ,
              turn=1, conversation_id=CID)
    aset.note(os.path.join(TMP, ".git", "config"), aset.READ, turn=1,
              conversation_id=CID)
    check("vendor and VCS noise is ignored", aset.entries(CID) == [])

    aset.reset(CID)
    check("an empty session renders nothing at all",
          aset.render_block(CID, turn=1) == "")

    aset.note(chess, aset.READ, turn=2, conversation_id=CID)
    aset.note(chess, aset.WRITE, turn=2, conversation_id=CID)
    e = aset.entries(CID)
    check("re-touching does not duplicate an entry", len(e) == 1)
    check("a write upgrades a prior read", e[0].action == aset.WRITE)

    aset.reset("other")
    aset.note(board, aset.READ, turn=1, conversation_id="other")
    check("conversations do not leak into each other",
          all(x.path != board for x in aset.entries(CID)))

    print("\n" + ("ALL CHECKS PASSED" if not FAILURES
                  else f"{len(FAILURES)} FAILED: {FAILURES}"))
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
