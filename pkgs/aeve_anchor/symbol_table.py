from aeve_anchor.markers import list_markers, MarkerInfo
from typing import Dict, List, Optional

class SymbolTable:
    def __init__(self, source: str, language: str):
        self.markers: Dict[str, MarkerInfo] = list_markers(source, language)
        self._by_name: Dict[str, List[str]] = {}
        
        for m_id, info in self.markers.items():
            if info.qualified_name not in self._by_name:
                self._by_name[info.qualified_name] = []
            self._by_name[info.qualified_name].append(m_id)

    def get(self, marker_id: str) -> Optional[MarkerInfo]:
        return self.markers.get(marker_id)

    def find_by_name(self, qualified_name: str) -> List[str]:
        return self._by_name.get(qualified_name, [])

    def all_markers(self) -> Dict[str, MarkerInfo]:
        return self.markers
