"""Compile every relations.scm and check it captures on a real sample."""
import os, glob
import tree_sitter
from tree_sitter_language_pack import get_parser, get_language

SAMPLES = {"python":"samples/python.py","javascript":"samples/javascript.js",
    "typescript":"samples/typescript.ts","java":"samples/java.java","go":"samples/go.go",
    "rust":"samples/rust.rs","ruby":"samples/ruby.rb","php":"samples/php.php",
    "cpp":"samples/cpp.cpp","c":"samples/c.c","kotlin":"samples/kotlin.kt",
    "swift":"samples/swift.swift","scala":"samples/scala.scala"}

def run(lang, qpath, sample):
    src = open(sample,"rb").read()
    tree = get_parser(lang).parse(src)
    q = tree_sitter.Query(get_language(lang), open(qpath).read())
    cur = tree_sitter.QueryCursor(q)
    caps = {}
    for _, cd in cur.matches(tree.root_node):
        for name, nodes in cd.items():
            for n in nodes:
                caps.setdefault(name, []).append(src[n.start_byte:n.end_byte].decode("utf8","replace"))
    return caps, None

print(f"{'lang':<12}{'compiles':>9}{'imports':>9}{'names':>7}{'inherit':>9}  sample captures")
ok = fail = 0
for lang, sample in SAMPLES.items():
    qp = f"aeve_graph/queries/{lang}-relations.scm"
    if not os.path.exists(qp): print(f"{lang:<12} NO QUERY FILE"); continue
    try:
        caps, err = run(lang, qp, sample)
    except Exception as e:
        print(f"{lang:<12}{'NO':>9}   compile error: {str(e)[:70]}"); fail += 1; continue
    if err: print(f"{lang:<12}{'yes':>9}   {err[:70]}"); fail += 1; continue
    im  = caps.get("import.module", []); nm = caps.get("import.name", [])
    ib  = caps.get("inherit.base", []);  ic = caps.get("inherit.child", [])
    good = bool(im) and (bool(ib) or lang == "c")
    ok += good; fail += (not good)
    ex = ", ".join((im[:2] + ib[:2]))[:52]
    print(f"{lang:<12}{'yes':>9}{len(im):>9}{len(nm):>7}{len(ib):>9}  {ex}")
print(f"\n{ok} languages fully working, {fail} need attention")
