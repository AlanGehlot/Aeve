from typing import Optional, Any, List, Dict, Tuple, Union, Callable
import hashlib
import re
from typing import Dict, List, Literal
from dataclasses import dataclass
import tree_sitter

class DuplicateMarkerError(Exception):
    def __init__(self, marker_id: str, locations: list[int]):
        self.marker_id = marker_id
        self.locations = locations
        super().__init__(f"Duplicate marker {marker_id} found at lines {locations}")

@dataclass
class MarkerInfo:
    line_number: int
    unit_start_line: int
    unit_end_line: int
    unit_type: str
    qualified_name: str
    content_snapshot: str
    node: tree_sitter.Node = None

# Regex to match marker comments
# Handles `# @aeve:xxxxxx` and `// @aeve:xxxxxx`
MARKER_REGEX = re.compile(r'^\s*(?:#|//)\s*@aeve:([0-9a-f]{6})\s*$')


def _comment_prefix(language: str) -> str:
    """A safe line-comment prefix for every language we physically mark."""
    slash = {"c", "cpp", "cuda", "objc", "java", "javascript", "js",
             "typescript", "ts", "tsx", "c_sharp", "csharp", "go", "rust",
             "kotlin", "swift", "scala", "dart", "php", "solidity", "zig"}
    return "//" if language.lower() in slash else "#"

def _get_parser(language: str) -> tree_sitter.Parser:
    try:
        import tree_sitter_language_pack as tslp
        # Normalize typescript and javascript aliases
        if language in ("ts", "tsx", "typescript"):
            lang_name = "typescript"
        elif language in ("js", "jsx", "javascript"):
            lang_name = "javascript"
        else:
            lang_name = language
        return tslp.get_parser(lang_name)
    except Exception as e:
        raise ValueError(f"Missing language binding for {language} ({e})")

def _extract_cpp_name(node: tree_sitter.Node) -> Optional[str]:
    decl = node.child_by_field_name("declarator") if node.type == "function_definition" else node
    if not decl:
        return None
    curr = decl
    while curr:
        if curr.type in ("identifier", "field_identifier", "qualified_identifier", "destructor_name", "operator_name"):
            return curr.text.decode("utf-8")
        inner = curr.child_by_field_name("declarator")
        if inner:
            curr = inner
        else:
            curr = next((c for c in curr.children if c.type in ("identifier", "field_identifier", "qualified_identifier", "destructor_name", "operator_name", "function_declarator", "pointer_declarator", "reference_declarator")), None)
            if curr and curr.type in ("identifier", "field_identifier", "qualified_identifier", "destructor_name", "operator_name"):
                return curr.text.decode("utf-8")
    return None

def _generate_id(node: tree_sitter.Node, unit_type: str, qual_name: str, existing: set[str]) -> str:
    # Deterministic ID based on qualified name
    base_string = f"{unit_type}:{qual_name}"
    hash_hex = hashlib.md5(base_string.encode()).hexdigest()[:6]
    
    # Handle extremely rare hash collisions or overloads
    marker_id = hash_hex
    counter = 1
    while marker_id in existing:
        marker_id = hashlib.md5(f"{base_string}_{counter}".encode()).hexdigest()[:6]
        counter += 1
        
    return marker_id

def _get_addressable_nodes(root_node, language: str) -> list[tuple[tree_sitter.Node, str, str]]:
    import os
    nodes = []
    
    # Normalize typescript and javascript aliases
    if language in ("ts", "tsx", "typescript"):
        lang_name = "typescript"
    elif language in ("js", "jsx", "javascript"):
        lang_name = "javascript"
    else:
        lang_name = language

    query_path = os.path.join(os.path.dirname(__file__), "queries", f"{lang_name}-tags.scm")
    if not os.path.exists(query_path):
        import logging
        logging.getLogger(__name__).warning(f"No SCM query file found for {lang_name}. Returning empty markers.")
        return []

    with open(query_path, "r", encoding="utf-8") as f:
        scm_text = f.read()

    parser = _get_parser(lang_name)
    query = tree_sitter.Query(parser.language, scm_text)
    cursor = tree_sitter.QueryCursor(query)
    
    # Process matches
    # cursor.matches() returns (pattern_index, captures_dict)
    # captures_dict maps capture names (e.g. "name.definition.class") to a list of nodes
    for match_idx, captures_dict in cursor.matches(root_node):
        # Find the name node and the full block node for this match
        name_node = None
        block_node = None
        unit_type = None
        
        for capture_name, captured_nodes in captures_dict.items():
            if not captured_nodes:
                continue
                
            if capture_name.startswith("name.definition."):
                name_node = captured_nodes[0]
                unit_type = capture_name.split(".")[-1]
            elif capture_name.startswith("definition."):
                block_node = captured_nodes[0]
                
        if name_node and block_node and unit_type:
            if unit_type == "constant":
                unit_type = "variable"

            name = name_node.text.decode("utf-8") if name_node.text else ""

            # Resolve qualified name by traversing up the block's parents
            qual_name = name
            in_class = False
            parent = block_node.parent
            while parent:
                if parent.type in ("class_definition", "class_declaration", "class_specifier", "struct_specifier"):
                    in_class = True
                    # Find the class name
                    c_name_node = next((c for c in parent.children if c.type in ("identifier", "name") or c.type.endswith("identifier")), None)
                    if not c_name_node and hasattr(parent, 'child_by_field_name'):
                        c_name_node = parent.child_by_field_name("name")
                    if c_name_node and c_name_node.text:
                        qual_name = f"{c_name_node.text.decode('utf-8')}.{qual_name}"
                parent = parent.parent

            # A function nested in a class is a METHOD. Most tags queries only
            # capture `name.definition.function` for every def, so the
            # class-membership walk above (already needed for the qualified
            # name) is what restores the distinction the queries dropped.
            if unit_type == "function" and in_class:
                unit_type = "method"

            nodes.append((block_node, unit_type, qual_name))
            
    return nodes

def insert_markers(source: str, language: str) -> str:
    parser = _get_parser(language)
    source_bytes = source.encode("utf-8")
    tree = parser.parse(source_bytes)
    
    # We need the source split into lines for easy insertion
    lines = source.splitlines(keepends=True)
    if not lines:
        return source
        
    # Check what IDs already exist to avoid regenerating them
    existing_ids = set()
    for line in lines:
        match = MARKER_REGEX.match(line)
        if match:
            existing_ids.add(match.group(1))
            
    addressable_nodes = _get_addressable_nodes(tree.root_node, language)
    
    # Pre-calculate IDs top-to-bottom to guarantee deterministic matching with list_markers
    node_to_id = {}
    for node, unit_type, qual_name in addressable_nodes:
        new_id = _generate_id(node, unit_type, qual_name, existing_ids)
        existing_ids.add(new_id)
        node_to_id[id(node)] = new_id

    # Sort nodes by start_point descending to insert from bottom to top
    # This ensures line insertions don't invalidate the row numbers of nodes above them.
    addressable_nodes.sort(key=lambda x: x[0].start_point[0], reverse=True)
    
    comment_prefix = _comment_prefix(language)
    
    for node, unit_type, qual_name in addressable_nodes:
        start_row = node.start_point[0]
        
        # Check if the line strictly above `start_row` is already a marker
        has_marker = False
        if start_row > 0:
            prev_line = lines[start_row - 1]
            if MARKER_REGEX.match(prev_line):
                has_marker = True
                
        # Also handle edge case where decorators exist. Tree-sitter includes decorators in the function_definition.
        # The start_row is the top-most decorator.
        if not has_marker:
            # Figure out indentation based on the node's line
            line_str = lines[start_row]
            indent = line_str[:len(line_str) - len(line_str.lstrip())]
            
            new_id = node_to_id[id(node)]
            marker_str = f"{indent}{comment_prefix} @aeve:{new_id}\n"
            lines.insert(start_row, marker_str)
            
    return "".join(lines)

def strip_markers(source: str, language: str) -> str:
    lines = source.splitlines(keepends=True)
    out_lines = [line for line in lines if not MARKER_REGEX.match(line)]
    return "".join(out_lines)

def list_markers(source: str, language: str) -> Dict[str, MarkerInfo]:
    """
    Virtual Anchoring: Maps AST nodes to deterministic IDs without modifying the source.
    """
    parser = _get_parser(language)
    source_bytes = source.encode("utf-8")
    tree = parser.parse(source_bytes)
    
    # Broken Syntax Trap Check
    if tree.root_node.has_error:
        import logging
        logging.getLogger(__name__).warning("File contains syntax errors. AST boundaries may be degraded.")
        
    lines = source.splitlines(keepends=False)
    addressable_nodes = _get_addressable_nodes(tree.root_node, language)
    
    markers: Dict[str, MarkerInfo] = {}
    existing_ids = set()
    
    for node, unit_type, qual_name in addressable_nodes:
        start_row = node.start_point[0]
        end_row = node.end_point[0]
        
        # Check for existing physical marker
        marker_id = None
        if start_row > 0:
            prev_line = lines[start_row - 1]
            match = MARKER_REGEX.match(prev_line)
            if match:
                marker_id = match.group(1)
                
        if not marker_id:
            marker_id = _generate_id(node, unit_type, qual_name, existing_ids)
            
        if marker_id in markers:
            raise DuplicateMarkerError(marker_id, [markers[marker_id].line_number, start_row + 1])
            
        existing_ids.add(marker_id)
        
        snippet_lines = lines[start_row:end_row + 1]
        content_snapshot = "\n".join(snippet_lines)
        
        info = MarkerInfo(
            line_number=start_row + 1,  # The line where the unit starts
            unit_start_line=start_row + 1,
            unit_end_line=end_row + 1,
            unit_type=unit_type,
            qualified_name=qual_name,
            content_snapshot=content_snapshot,
            node=node
        )
        markers[marker_id] = info
        
    return markers

def list_all_addressable_units(source: str, language: str) -> List[MarkerInfo]:
    parser = _get_parser(language)
    source_bytes = source.encode("utf-8")
    tree = parser.parse(source_bytes)
    
    lines = source.splitlines(keepends=False)
    if not lines:
        return []
        
    addressable_nodes = _get_addressable_nodes(tree.root_node, language)
    
    units = []
    for node, unit_type, qual_name in addressable_nodes:
        start_row = node.start_point[0]
        end_row = node.end_point[0]
        snippet_lines = lines[start_row:end_row + 1]
        content_snapshot = "\n".join(snippet_lines)
        
        info = MarkerInfo(
            line_number=-1,
            unit_start_line=start_row + 1,
            unit_end_line=end_row + 1,
            unit_type=unit_type,
            qualified_name=qual_name,
            content_snapshot=content_snapshot,
            node=node
        )
        units.append(info)
        
    return units
