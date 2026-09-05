#!/usr/bin/env python3
"""
Manage the standing instructions Aeve has learned.

    python aeve_rules.py list                 show every rule
    python aeve_rules.py remove <id>          delete one permanently
    python aeve_rules.py off <id>             keep it on file, stop applying it
    python aeve_rules.py on  <id>             re-enable it
    python aeve_rules.py clear                remove all of them
    python aeve_rules.py add "<rule text>"    add one by hand

Rules live in AEVE_RULES.md at the project root - editing that file by hand
does the same thing.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from memory.directives import DirectiveStore, FILENAME


def main():
    args = sys.argv[1:]
    proj = os.environ.get("AEVE_PROJECT", os.getcwd())
    store = DirectiveStore(proj)
    cmd = args[0] if args else "list"

    if cmd == "list":
        rules = store.load()
        if not rules:
            print(f"No learned rules yet ({os.path.join(proj, FILENAME)} not created).")
            return
        print(f"{len(rules)} rule(s) in {store.path}\n")
        for d in rules:
            print(f"  [{'on ' if d.active else 'off'}] {d.id}  {d.text}")
            if d.note:
                print(f"        {d.note}")
    elif cmd == "remove" and len(args) > 1:
        print("removed" if store.remove(args[1]) else "no such rule")
    elif cmd in ("off", "on") and len(args) > 1:
        ok = store.set_active(args[1], cmd == "on")
        print(f"turned {cmd}" if ok else "no such rule")
    elif cmd == "clear":
        store.clear(); print("all rules removed")
    elif cmd == "add" and len(args) > 1:
        rid = store.add(args[1], quote="added by hand")
        print(f"added {rid}" if rid else "duplicate of an existing rule")
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
