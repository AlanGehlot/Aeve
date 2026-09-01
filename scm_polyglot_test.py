"""scm_polyglot_test -- is the .scm dependency actually carrying a second language?

The claim under test is the one the design rests on: nothing about Python is
written down, so pointing the corpus at Rust or C++ should work. This does not
argue about that -- it runs the pipeline on real Rust and C++ source and prints
what each stage does with it.

Five stages, and each is reported PASS or FAIL on its own, because they fail
independently and a single verdict would hide which one is the wall:

  1  VOCABULARY   does c2e_scm.load read the language's keywords and operators?
  2  DISCOVERY    does the corpus walker find the files at all?
  3  COMMENTS     does _strip remove this language's comments?
  4  TOKENISER    can _TOK even emit this language's operators?
  5  FUNCTIONS    does func_map find the functions in a braced language?

Run once per language; LANG is read from C2E_LANG at import time, so this has
to be a fresh process each time.

    C2E_LANG=rust python scm_polyglot_test.py rust
    C2E_LANG=cpp  python scm_polyglot_test.py cpp
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

SRC = {
    "rust": ("lib.rs", '''\
// A cache with a deliberate off-by-one, in ordinary Rust.
use std::collections::HashMap;

pub struct Cache {
    slots: HashMap<String, u64>,
    limit: usize,
}

impl Cache {
    pub fn new(limit: usize) -> Self {
        Cache { slots: HashMap::new(), limit }
    }

    /// Returns true when the key was stored.
    pub fn put(&mut self, key: &str, val: u64) -> bool {
        if self.slots.len() >= self.limit {
            return false;
        }
        self.slots.insert(key.to_string(), val);
        true
    }

    pub fn get(&self, key: &str) -> Option<u64> {
        match self.slots.get(key) {
            Some(v) => Some(*v),
            None => None,
        }
    }
}
'''),
    "cpp": ("cache.cpp", '''\
// A cache with a deliberate off-by-one, in ordinary C++.
#include <string>
#include <unordered_map>

class Cache {
 public:
  explicit Cache(size_t limit) : limit_(limit) {}

  /* Returns true when the key was stored. */
  bool Put(const std::string& key, uint64_t val) {
    if (slots_.size() >= limit_) {
      return false;
    }
    slots_[key] = val;
    return true;
  }

  bool Has(const std::string& key) const {
    return slots_.find(key) != slots_.end();
  }

 private:
  std::unordered_map<std::string, uint64_t> slots_;
  size_t limit_;
};
'''),
}

#: What each language must be able to say. Ordinary control flow and
#: arithmetic -- nothing exotic, nothing this test invented.
NEED_KW = {
    "rust": ["fn", "let", "match", "if", "else", "return", "impl", "struct"],
    "cpp": ["if", "else", "return", "for", "while", "class", "public",
            "private"],
}
NEED_OP = {
    "rust": ["==", "!=", ">=", "+", "-", "&&", "||", "::", "=>"],
    "cpp": ["==", "!=", ">=", "+", "-", "&&", "||", "::", "->"],
}
NEED_WORDS = {"rust": ["true", "false"], "cpp": ["true", "false"]}
#: The functions a reader would name in each file.
NEED_FNS = {"rust": ["new", "put", "get"], "cpp": ["Put", "Has"]}
COMMENT_GIVEAWAY = {"rust": "deliberate", "cpp": "deliberate"}

fails = []


def check(no, name, ok, detail):
    fails.append(name) if not ok else None
    print(f"\n  {no}  {name:12s} {'PASS' if ok else 'FAIL'}")
    for line in detail:
        print(f"       {line}")


def main():
    lang = (sys.argv[1] if len(sys.argv) > 1 else "rust").lower()
    if os.environ.get("C2E_LANG", "") != lang:
        # `c2e_web` reads C2E_LANG at IMPORT time and builds KEYWORD, PUNCT
        # and SWAPPABLE as module constants, so the language cannot be changed
        # once it is imported. Re-exec rather than make the caller remember.
        os.environ["C2E_LANG"] = lang
        os.execv(sys.executable, [sys.executable, os.path.abspath(__file__),
                                  lang])
    fname, text = SRC[lang]
    d = tempfile.mkdtemp()
    path = os.path.join(d, fname)
    open(path, "w", encoding="utf-8").write(text)

    import c2e_scm
    import c2e_web as W
    import code2english as c2e

    print(f"\n{'=' * 70}\n  {lang.upper()}   {fname}\n{'=' * 70}")

    # 1 --------------------------------------------------------------- vocab
    g = c2e_scm.load(lang, "queries") or c2e_scm.load(lang)
    kw_miss = [k for k in NEED_KW[lang] if k not in g.keywords]
    # Operators against operators|punct on purpose. A grammar is free to call
    # `::` punctuation rather than an operator, and that is its business; the
    # question here is only whether the vocabulary KNOWS the token at all. A
    # token in neither set reaches the web as an unclassified identifier.
    known_ops = set(g.operators) | set(g.punct)
    op_miss = [o for o in NEED_OP[lang] if o not in known_ops]
    wd_miss = [w for w in NEED_WORDS[lang] if w not in g.words]
    check(1, "VOCABULARY", not (kw_miss or op_miss or wd_miss), [
        f"read {len(g.keywords)} keywords, {len(g.operators)} operators, "
        f"{len(g.words)} value words",
        f"missing keywords : {kw_miss or 'none'}",
        f"missing operators: {op_miss or 'none'}",
        f"missing booleans : {wd_miss or 'none'}",
    ])

    # 2 ----------------------------------------------------------- discovery
    found = c2e.walk_python(d)
    check(2, "DISCOVERY", bool(found), [
        f"walk_python({os.path.basename(d)}) returned {len(found)} file(s)",
        "the corpus walker decides what a source file is; if it returns "
        "nothing here",
        "then no vocabulary, however well read, is ever applied to this "
        "language",
    ])

    # 3 ------------------------------------------------------------ comments
    stripped = W._strip(text)
    leaked = COMMENT_GIVEAWAY[lang] in stripped
    check(3, "COMMENTS", not leaked, [
        f"the word {COMMENT_GIVEAWAY[lang]!r} appears only inside comments",
        f"after _strip it is {'STILL THERE' if leaked else 'gone'}",
        "comment prose left in the corpus becomes identifiers and is indexed "
        "as code",
    ])

    # 4 ----------------------------------------------------------- tokeniser
    probe = {"rust": "if a != b && x::y => c", "cpp": "if (a != b && p->x) {"}[lang]
    toks = [t for t in W.line_tokens(probe)]
    want = {"rust": ["!=", "&&", "::", "=>"], "cpp": ["!=", "&&", "->"]}[lang]
    tok_miss = [o for o in want if o not in toks]
    check(4, "TOKENISER", not tok_miss, [
        f"input : {probe}",
        f"tokens: {toks}",
        f"operators the tokeniser could not emit: {tok_miss or 'none'}",
        "_TOK's operator alternation is written out in the regex, so an "
        "operator",
        "the language HAS and the .scm KNOWS can still never reach the web",
    ])

    # 5 ----------------------------------------------------------- functions
    m = W.func_map(text.splitlines())
    got = sorted(set(v for v in m.values() if v))
    fn_miss = [f for f in NEED_FNS[lang] if f not in got]
    check(5, "FUNCTIONS", not fn_miss, [
        f"func_map named: {got or 'nothing'}",
        f"expected      : {NEED_FNS[lang]}",
        f"missing       : {fn_miss or 'none'}",
        "func_map closes a block on INDENTATION. A braced language re-opens "
        "at the",
        "same indent, so the map is wrong wherever the brace and the indent "
        "disagree",
    ])

    print(f"\n{'=' * 70}")
    if fails:
        print(f"  {len(fails)} of 5 stages FAILED for {lang}: "
              f"{', '.join(fails)}")
        print("  The vocabulary being read from .scm is real, and it is not "
              "sufficient:")
        print("  a stage that hardcodes Python downstream of it is a wall "
              "just the same.")
    else:
        print(f"  all 5 stages pass for {lang}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
