"""
Generate + verify {lang}-tags.scm queries for Aeve from grammar introspection.

For each language we have a sample for: parse it with the pack grammar, find the
definition-like nodes, work out how to capture each one's name, emit a query in
Aeve's `name.definition.X` / `definition.X` convention, then VERIFY the query
compiles against the grammar AND re-extracts the definitions from the sample via
the same match path markers.py uses. Only verified queries are written out.
"""
import os
import tree_sitter as ts
import tree_sitter_language_pack as tslp

OUT = "/root/aeve_new_queries"
os.makedirs(OUT, exist_ok=True)

# node-type substring -> Aeve unit type. Order matters (first hit wins).
UNIT_MAP = [
    ("class", "class"), ("struct", "class"), ("interface", "interface"),
    ("protocol", "interface"), ("trait", "interface"), ("enum", "enum"),
    ("module", "module"), ("namespace", "module"), ("package", "module"),
    ("method", "method"), ("constructor", "method"),
    ("function", "function"), ("func", "function"), ("subroutine", "function"),
    ("procedure", "function"), ("proc", "function"), ("routine", "function"),
    ("macro", "function"), ("predicate", "function"),
    # 'type' BEFORE the fallbacks so typeDef -> type, not function
    ("type", "type"), ("signature", "type"),
    ("record", "class"), ("union", "class"),
    ("contract", "class"), ("table", "class"),
]

# node-type substrings that mark a definition worth tagging
DEF_HINTS = ("function", "func", "method", "class", "struct", "interface",
             "protocol", "trait", "enum", "module", "namespace", "package",
             "subroutine", "procedure", "proc", "macro", "predicate", "rule",
             "record", "union", "contract", "signature", "constructor",
             "type_declaration", "type_definition", "type_alias", "type_spec",
             "typedef", "routine", "create_table", "create_function",
             "definition", "declaration", "_item", "_defn")

NAME_TYPES = ("identifier", "name", "word", "symbol", "constant",
              "type_identifier", "field_identifier", "term", "ident", "atom",
              "variable")

# wrapper node types whose inner identifier is the real name
NAME_WRAPPERS = ("reference", "object_reference", "type_name", "long_identifier",
                 "property_or_ident", "identifier", "name", "scoped", "qualified",
                 "dotted", "symbol", "class_identifier")
# never descend into these looking for a name (they hold params/bodies)
NOT_NAME = ("param", "argument", "arg", "body", "block", "field", "clause",
            "return", "type_desc", "paramlist", "parameters", "arguments")


def unit_of(node_type: str):
    t = node_type.lower()
    for key, unit in UNIT_MAP:
        if key in t:
            return unit
    return None


def is_def_type(node_type: str) -> bool:
    t = node_type.lower()
    if not any(h in t for h in DEF_HINTS):
        return False
    # avoid obvious non-defs
    bad = ("call", "reference", "argument", "parameter", "expression_statement",
           "type_identifier", "primitive", "return", "assignment")
    return not any(b in t for b in bad)


def _is_name_type(t: str) -> bool:
    return any(t == nt or t.endswith("_" + nt) or t.endswith(nt) for nt in NAME_TYPES)


def _first_ident_type(node, depth=2):
    """Type of the first identifier-ish descendant (shallow), or None."""
    if depth < 0:
        return None
    for c in node.named_children:
        if _is_name_type(c.type):
            return c.type
    for c in node.named_children:
        if any(b in c.type.lower() for b in NOT_NAME):
            continue
        inner = _first_ident_type(c, depth - 1)
        if inner:
            return inner
    return None


def name_capture(node):
    """How to capture this node's name:
       ('field', T) | ('child', T) | ('field_nested', WRAP, INNER)
       | ('nested', WRAP, INNER) | None."""
    nm = node.child_by_field_name("name")
    if nm is not None and nm.is_named:
        if _is_name_type(nm.type):
            return ("field", nm.type)
        inner = _first_ident_type(nm)
        if inner:
            return ("field_nested", nm.type, inner)
    for c in node.named_children:                       # direct identifier child
        if _is_name_type(c.type):
            return ("child", c.type)
    for c in node.named_children:                       # descend a name-wrapper
        tl = c.type.lower()
        if any(b in tl for b in NOT_NAME):
            continue
        if any(w in tl for w in NAME_WRAPPERS):
            inner = _first_ident_type(c)
            if inner:
                return ("nested", c.type, inner)
    return None


def collect(root):
    """Discovered {(node_type, unit, name_capture_tuple)} from the sample."""
    found = {}
    stack = [root]
    while stack:
        n = stack.pop()
        if n.is_named and is_def_type(n.type):
            unit = unit_of(n.type)
            nc = name_capture(n)
            if unit and nc:
                found[(n.type, unit, nc)] = found.get((n.type, unit, nc), 0) + 1
        stack.extend(n.children)
    return found


def make_query(found) -> str:
    lines = ["; auto-generated + verified tag query (definitions)"]
    seen = set()
    for (ntype, unit, nc), _ in sorted(found.items(), key=lambda x: str(x[0])):
        if (ntype, unit) in seen:
            continue
        seen.add((ntype, unit))
        cap = f"@name.definition.{unit}"
        if nc[0] == "field":
            pat = f"({ntype} name: ({nc[1]}) {cap}) @definition.{unit}"
        elif nc[0] == "child":
            pat = f"({ntype} ({nc[1]}) {cap}) @definition.{unit}"
        elif nc[0] == "field_nested":
            pat = f"({ntype} name: ({nc[1]} ({nc[2]}) {cap})) @definition.{unit}"
        else:  # nested
            pat = f"({ntype} ({nc[1]} ({nc[2]}) {cap})) @definition.{unit}"
        lines.append(pat)
    return "\n".join(lines) + "\n"


def extract(root, scm, lang):
    """Replicate markers._get_addressable_nodes to count real extractions."""
    parser = tslp.get_parser(lang)
    q = ts.Query(parser.language, scm)
    cur = ts.QueryCursor(q)
    out = []
    for _, caps in cur.matches(root):
        name_node = block = unit = None
        for cap, nodes in caps.items():
            if not nodes:
                continue
            if cap.startswith("name.definition."):
                name_node = nodes[0]; unit = cap.split(".")[-1]
            elif cap.startswith("definition."):
                block = nodes[0]
        if name_node is not None and block is not None:
            nm = name_node.text.decode("utf-8", "replace") if name_node.text else ""
            if nm:
                out.append((unit, nm))
    return out


def run(lang, sample, expect):
    try:
        parser = tslp.get_parser(lang)
    except Exception as e:
        return (lang, "NO_GRAMMAR", str(e)[:50], 0)
    tree = parser.parse(sample.encode("utf-8"))
    err = tree.root_node.has_error
    found = collect(tree.root_node)
    if not found:
        return (lang, "NO_DEFS", f"err={err}", 0)
    scm = make_query(found)
    try:
        got = extract(tree.root_node, scm, lang)
    except Exception as e:
        return (lang, "QUERY_FAIL", str(e)[:60], 0)
    names = {n for _, n in got}
    hit = sum(1 for e in expect if e in names)
    status = "OK" if hit >= max(1, len(expect) - 1) else ("PARTIAL" if hit else "MISS")
    if status in ("OK", "PARTIAL"):
        with open(os.path.join(OUT, f"{lang}-tags.scm"), "w") as f:
            f.write(scm)
    return (lang, status, f"{hit}/{len(expect)} names, {len(got)} defs, err={err}", len(got))


# --------------------------------------------------------------------------- #
# sample bank: {lang: (source, [expected symbol names])}
# --------------------------------------------------------------------------- #
SAMPLES = {
    "sql": ("CREATE TABLE users (id INT);\nCREATE FUNCTION add_one(a INT) RETURNS INT AS 'SELECT a+1';\n",
            ["users", "add_one"]),
    "perl": ("package Foo;\nsub greet { my $n = shift; return $n; }\nsub bye { return 1; }\n",
             ["Foo", "greet", "bye"]),
    "groovy": ("class Foo {\n  def bar(x) { return x }\n  int baz() { 1 }\n}\n",
               ["Foo", "bar", "baz"]),
    "tcl": ("proc greet {name} { return $name }\nproc bye {} { return 1 }\n",
            ["greet", "bye"]),
    "scheme": ("(define (greet name) name)\n(define pi 3.14)\n", ["greet", "pi"]),
    "objc": ("@interface Foo : NSObject\n- (void)bar;\n@end\n@implementation Foo\n- (void)bar {}\n@end\n",
             ["Foo", "bar"]),
    "powershell": ("function Get-Thing { param($x) return $x }\nfunction Set-Thing {}\n",
                   ["Get-Thing", "Set-Thing"]),
    "gdscript": ("class_name Player\nfunc greet(name):\n\treturn name\nfunc bye():\n\tpass\n",
                 ["greet", "bye"]),
    "nim": ("proc greet(name: string): string = name\ntype Foo = object\n  x: int\n",
            ["greet", "Foo"]),
    "crystal": ("def greet(name)\n  name\nend\nclass Foo\n  def bar\n  end\nend\n",
                ["greet", "Foo", "bar"]),
    "vala": ("class Foo : Object {\n  public void bar() {}\n  public int baz() { return 1; }\n}\n",
             ["Foo", "bar", "baz"]),
    "erlang": ("-module(foo).\n-export([greet/1]).\ngreet(Name) -> Name.\nbye() -> ok.\n",
               ["greet", "bye"]),
    "fsharp": ("module Foo\nlet greet name = name\ntype Bar() =\n  member this.Baz() = 1\n",
               ["greet", "Bar", "Baz"]),
    "vim": ("function! Greet(name)\n  return a:name\nendfunction\nfunc Bye()\nendfunc\n",
            ["Greet", "Bye"]),
    "fish": ("function greet\n  echo $argv\nend\nfunction bye\nend\n", ["greet", "bye"]),
    "nushell": ("def greet [name] { $name }\ndef bye [] { 1 }\n", ["greet", "bye"]),
    "hare": ("fn greet(name: str) str = name;\nfn bye() void = void;\n", ["greet", "bye"]),
    "odin": ("greet :: proc(name: string) -> string { return name }\nFoo :: struct { x: int }\n",
             ["greet", "Foo"]),
    "cobol": ("       IDENTIFICATION DIVISION.\n       PROGRAM-ID. HELLO.\n       PROCEDURE DIVISION.\n       DISPLAY 'HI'.\n",
              ["HELLO"]),
    "ada": ("procedure Greet is\nbegin\n   null;\nend Greet;\n", ["Greet"]),
    "tsx": ("function greet(name: string) { return name; }\nclass Foo { bar() {} }\n",
            ["greet", "Foo", "bar"]),
    "graphql": ("type User { id: ID name: String }\ntype Query { user: User }\n",
                ["User", "Query"]),
    "proto": ("message User { int32 id = 1; }\nservice Api { rpc Get(User) returns (User); }\n",
              ["User", "Api"]),
    "thrift": ("struct User { 1: i32 id }\nservice Api { User get(1: i32 id) }\n",
               ["User", "Api"]),
    "cuda": ("__global__ void kernel(int* a) {}\nint host() { return 0; }\n",
             ["kernel", "host"]),
    "glsl": ("float square(float x) { return x*x; }\nvoid main() {}\n", ["square", "main"]),
    "hlsl": ("float square(float x) { return x*x; }\nvoid main() {}\n", ["square", "main"]),
    "wgsl": ("fn square(x: f32) -> f32 { return x*x; }\nfn main() {}\n", ["square", "main"]),
    "smali": (".class public LFoo;\n.method public bar()V\n.end method\n", ["bar"]),
    "starlark": ("def greet(name):\n    return name\ndef bye():\n    pass\n", ["greet", "bye"]),
    "awk": ("function greet(name) { return name }\nfunction bye() { return 1 }\n", ["greet", "bye"]),
    "v": ("fn greet(name string) string { return name }\nstruct Foo { x int }\n", ["greet", "Foo"]),
    "haxe": ("class Foo {\n  public function bar() {}\n  function baz() {}\n}\n", ["Foo", "bar", "baz"]),
    "sml": ("fun greet name = name\nstructure Foo = struct val x = 1 end\n", ["greet", "Foo"]),
    "applescript": ("on greet(name)\n  return name\nend greet\n", ["greet"]),
    "verilog": ("module foo;\nfunction integer greet;\nendfunction\nendmodule\n", ["foo", "greet"]),
    "actionscript": ("class Foo {\n  function bar():void {}\n}\n", ["Foo", "bar"]),
    "apex": ("public class Foo {\n  public void bar() {}\n  public Integer baz() { return 1; }\n}\n",
             ["Foo", "bar", "baz"]),
    "ballerina": ("function greet(string name) returns string { return name; }\n", ["greet"]),
    "cairo": ("fn greet(name: felt252) -> felt252 { name }\nfn bye() {}\n", ["greet", "bye"]),
    "move": ("module foo {\n  public fun greet() {}\n  fun bye() {}\n}\n", ["greet", "bye"]),
    "mojo": ("fn greet(name: String) -> String:\n    return name\nstruct Foo:\n    var x: Int\n", ["greet", "Foo"]),
    "prolog": ("greet(Name) :- true.\nbye :- true.\n", ["greet", "bye"]),
    "hack": ("class Foo {\n  public function bar(): void {}\n}\nfunction greet(): void {}\n",
             ["Foo", "bar", "greet"]),
}


def main():
    rows = []
    for lang, (src, exp) in sorted(SAMPLES.items()):
        rows.append(run(lang, src, exp))
    ok = [r for r in rows if r[1] == "OK"]
    partial = [r for r in rows if r[1] == "PARTIAL"]
    bad = [r for r in rows if r[1] not in ("OK", "PARTIAL")]
    for r in rows:
        print(f"  {r[0]:12s} {r[1]:10s} {r[2]}")
    print(f"\nWROTE {len(ok)+len(partial)} queries  (OK={len(ok)} PARTIAL={len(partial)} FAILED={len(bad)})")


if __name__ == "__main__":
    main()
