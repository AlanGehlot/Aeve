import tree_sitter_language_pack as tslp
import tree_sitter
lang = tslp.get_language('c')
parser = tslp.get_parser('c')
tree = parser.parse(b'void foo() {}')
query = tree_sitter.Query(lang, '(_) @cap')
cursor = tree_sitter.QueryCursor(query)
for item in cursor.matches(tree.root_node):
    print(type(item), len(item))
    print(item)
    break
