import logging
from typing import Literal, List, Optional
from dataclasses import dataclass

from aeve_anchor.markers import MarkerInfo, DuplicateMarkerError
from aeve_anchor.symbol_table import SymbolTable

logger = logging.getLogger(__name__)

@dataclass
class ResolveResult:
    status: Literal["found", "not_found", "ambiguous"]
    marker_info: Optional[MarkerInfo] = None
    candidates: Optional[List[MarkerInfo]] = None

def resolve(current_file_path: str, marker_id: str, language: str) -> ResolveResult:
    """
    1. Read the CURRENT file from disk fresh.
    2. Build a fresh SymbolTable from it.
    3. Look up marker_id.
    """
    with open(current_file_path, 'r', encoding='utf-8') as f:
        source = f.read()
        
    try:
        table = SymbolTable(source, language)
    except DuplicateMarkerError as e:
        logger.error(f"DuplicateMarkerError during resolve: {e}")
        # Spec: DuplicateMarkerError raised -> status="ambiguous"
        # We can't build a safe symbol table if there's duplicates.
        return ResolveResult(status="ambiguous", candidates=[])
        
    marker_info = table.get(marker_id)
    if marker_info is not None:
        return ResolveResult(status="found", marker_info=marker_info)
        
    return ResolveResult(status="not_found")


