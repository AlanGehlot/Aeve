"""
Learned standing instructions ("directives").

When the user says something that should apply beyond the current task -
"stop hardcoding config values", "put a comment header on every new file" -
it is captured here and injected into the system prompt on every later run.

Backed by a plain markdown file at the project root so the user can read, edit,
disable or delete rules with any editor, and so it diffs in git:

    # Aeve Learned Rules
    <!-- Managed by Aeve. Delete a line to remove a rule.
         Change [x] to [ ] to keep it on file but stop applying it. -->

    - [x] `a3f21c` Never hardcode config values; read them from settings.
          <!-- learned 2026-08-16 · "stop hardcoding this, read it from config" -->
    - [ ] `9b77e0` Put a comment header at the top of every new file.

[x] active, [ ] disabled. Nothing is ever silently rewritten: the extractor
appends, and only the user removes.
"""
import os
import re
import hashlib
import datetime

FILENAME = "AEVE_RULES.md"

HEADER = """# Aeve Learned Rules

<!-- Managed by Aeve. These are standing instructions captured from your own
     messages and applied to every future task in this project.
     - Delete a line to remove that rule permanently.
     - Change [x] to [ ] to keep the rule on file but stop applying it.
     - You can also add your own rules by hand in the same format. -->
"""

LINE_RE = re.compile(
    r"^- \[(?P<state>[ xX])\]\s+`(?P<id>[0-9a-f]{6})`\s+(?P<text>.+?)\s*$")
NOTE_RE = re.compile(r"^\s+<!--\s*(?P<note>.*?)\s*-->\s*$")


class Directive:
    __slots__ = ("id", "text", "active", "note")

    def __init__(self, id, text, active=True, note=""):
        self.id, self.text, self.active, self.note = id, text, active, note

    def __repr__(self):
        return f"<Directive {self.id} {'on' if self.active else 'off'}: {self.text[:40]}>"


class DirectiveStore:
    def __init__(self, project_dir: str, filename: str = FILENAME):
        self.path = os.path.join(project_dir, filename)

    # ---------------------------------------------------------------- read
    def load(self):
        if not os.path.exists(self.path):
            return []
        out = []
        try:
            lines = open(self.path, encoding="utf-8").read().split("\n")
        except OSError:
            return []
        for i, line in enumerate(lines):
            m = LINE_RE.match(line)
            if not m:
                continue
            note = ""
            if i + 1 < len(lines):
                nm = NOTE_RE.match(lines[i + 1])
                if nm:
                    note = nm.group("note")
            out.append(Directive(m.group("id"), m.group("text").strip(),
                                 m.group("state").lower() == "x", note))
        return out

    def active(self):
        return [d for d in self.load() if d.active]

    # --------------------------------------------------------------- write
    @staticmethod
    def make_id(text):
        norm = re.sub(r"[^a-z0-9 ]", "", text.lower())
        norm = re.sub(r"\s+", " ", norm).strip()
        return hashlib.sha256(norm.encode()).hexdigest()[:6]

    @staticmethod
    def _norm(text):
        return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", "", text.lower())).strip()

    def is_duplicate(self, text):
        """True if an existing rule says substantially the same thing."""
        n = self._norm(text)
        if not n:
            return True
        for d in self.load():
            dn = self._norm(d.text)
            if dn == n:
                return True
            # containment either way catches rephrasings of the same rule
            if len(n) > 12 and len(dn) > 12 and (n in dn or dn in n):
                return True
        return False

    def add(self, text, quote="", when=None):
        """Append a rule. Returns its id, or None if it duplicates an existing one."""
        text = " ".join(text.split()).rstrip(".") + "."
        if self.is_duplicate(text):
            return None
        rid = self.make_id(text)
        when = when or datetime.date.today().isoformat()
        note = f"learned {when}" + (f' · "{quote.strip()}"' if quote else "")
        if not os.path.exists(self.path):
            body = HEADER + "\n"
        else:
            body = open(self.path, encoding="utf-8").read().rstrip("\n") + "\n"
        body += f"\n- [x] `{rid}` {text}\n      <!-- {note} -->\n"
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(body)
        os.replace(tmp, self.path)
        return rid

    def _rewrite(self, keep_fn=None, toggle_id=None, state=None):
        if not os.path.exists(self.path):
            return False
        lines = open(self.path, encoding="utf-8").read().split("\n")
        out, changed, i = [], False, 0
        while i < len(lines):
            m = LINE_RE.match(lines[i])
            if not m:
                out.append(lines[i]); i += 1; continue
            d = Directive(m.group("id"), m.group("text").strip(),
                          m.group("state").lower() == "x")
            note_line = lines[i + 1] if i + 1 < len(lines) and NOTE_RE.match(lines[i + 1]) else None
            if keep_fn is not None and not keep_fn(d):
                changed = True
                i += 2 if note_line is not None else 1
                continue
            if toggle_id and d.id == toggle_id:
                mark = "x" if state else " "
                out.append(f"- [{mark}] `{d.id}` {d.text}")
                changed = True
            else:
                out.append(lines[i])
            if note_line is not None:
                out.append(note_line); i += 2
            else:
                i += 1
        if changed:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8", newline="") as f:
                f.write("\n".join(out))
            os.replace(tmp, self.path)
        return changed

    def remove(self, rule_id):
        return self._rewrite(keep_fn=lambda d: d.id != rule_id)

    def clear(self):
        return self._rewrite(keep_fn=lambda d: False)

    def set_active(self, rule_id, active=True):
        return self._rewrite(toggle_id=rule_id, state=active)

    # -------------------------------------------------------------- prompt
    def render_for_prompt(self):
        """The block injected into the system prompt. Empty when there is nothing."""
        act = self.active()
        if not act:
            return ""
        body = "\n".join(f"- {d.text}" for d in act)
        return (
            "\n--- STANDING INSTRUCTIONS FROM THE USER ---\n"
            "These were given in earlier sessions and apply to all work in this "
            "project unless the user overrides them now.\n"
            f"{body}\n"
            f"(Source: {FILENAME} - the user can edit or delete any of these.)\n")
