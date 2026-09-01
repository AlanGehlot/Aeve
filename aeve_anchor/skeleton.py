from typing import Dict, List, Optional
import tree_sitter
from aeve_anchor.symbol_table import SymbolTable

def _extract_docstring(node: tree_sitter.Node, source_bytes: bytes) -> Optional[str]:
    """Extract docstring from a function/class body block if present (Python)."""
    target = node
    while target.type == "decorated_definition":
        inner = next((c for c in target.children if c.type in ("function_definition", "class_definition", "decorated_definition")), None)
        if not inner:
            break
        target = inner

    # Look for a 'block' child
    block = next((c for c in target.children if c.type == "block"), None)
    if not block or not block.children:
        return None
        
    first_stmt = block.children[0]
    if first_stmt.type == "expression_statement":
        expr = first_stmt.children[0]
        if expr.type == "string":
            return expr.text.decode("utf-8")
    return None

def _get_signature_bytes(node: tree_sitter.Node, language: str, source_bytes: bytes) -> bytes:
    """Extract just the signature bytes of the node, omitting the body."""
    if language == "python":
        # Keep everything up to the ':'
        target = node
        while target.type == "decorated_definition":
            inner = next((c for c in target.children if c.type in ("function_definition", "class_definition", "decorated_definition")), None)
            if not inner:
                break
            target = inner
        colon = next((c for c in reversed(target.children) if c.type == ":"), None)
        if colon:
            return source_bytes[node.start_byte:colon.end_byte]
            
    elif language == "cpp":
        # Keep everything before the body block (compound_statement)
        body = next((c for c in reversed(node.children) if c.type == "compound_statement"), None)
        if body:
            # We want bytes from node.start_byte to body.start_byte
            return source_bytes[node.start_byte:body.start_byte].strip()
            
    elif language in ("typescript", "ts", "javascript", "js"):
        body = next((c for c in reversed(node.children) if c.type in ("statement_block", "class_body")), None)
        if body:
            return source_bytes[node.start_byte:body.start_byte].strip()

    # Fallback if parsing structure is weird: just return the first line
    lines = source_bytes[node.start_byte:node.end_byte].split(b'\n')
    return lines[0] if lines else b""

def generate_skeleton(source: str, language: str) -> Dict[str, str]:
    """
    Generates a compressed skeleton of the source code.
    Returns a mapping of marker_id -> skeleton block string.
    """
    table = SymbolTable(source, language)
    source_bytes = source.encode("utf-8")
    
    skel_map = {}
    source_lines = source.splitlines()
    
    for marker_id, unit in table.markers.items():
        if not unit.node:
            continue
            
        node = unit.node
        
        # 1. The Marker Line
        # We generate a virtual marker string since they are no longer physical
        start_row = node.start_point[0]
        if 0 <= start_row < len(source_lines):
            line_str = source_lines[start_row]
            indent = line_str[:len(line_str) - len(line_str.lstrip())]
        else:
            indent = ""
            
        batch_start = max(1, (unit.unit_start_line - 1) // 50 + 1)
        batch_end = max(1, (unit.unit_end_line - 1) // 50 + 1)
        if batch_start == batch_end:
            batch_str = f"batch{batch_start}"
        else:
            batch_str = f"batch{batch_start}-{batch_end}"
        marker_text = f"[{batch_str}]"
        # 2. The Signature
        sig_bytes = _get_signature_bytes(node, language, source_bytes)
        sig_str = sig_bytes.decode("utf-8")
        
        # 3. The Docstring
        doc_str = _extract_docstring(node, source_bytes)
        
        # Assemble
        inner_indent = indent + "    "
        
        # Indent all lines of the signature
        # Avoid double-indenting: only add indent to lines that don't already have it
        sig_lines = sig_str.split("\n")
        indented_parts = []
        for line in sig_lines:
            stripped = line.lstrip()
            if stripped and not line.startswith(indent):
                indented_parts.append(indent + stripped)
            else:
                indented_parts.append(line)
        indented_sig = "\n".join(indented_parts)
        
        output_block = f"{marker_text}\n{indented_sig}\n"
        if doc_str:
            # doc_str already contains triple-quotes from AST; don't wrap in repr()
            output_block += f"{inner_indent}{doc_str}\n"
        output_block += f"{inner_indent}...\n"
        
        skel_map[marker_id] = output_block.strip()
        
    return skel_map
