from typing import List, Set, Dict, Optional
import hashlib
import tree_sitter
from aeve_anchor.symbol_table import SymbolTable
from aeve_anchor.skeleton import generate_skeleton
from aeve_anchor.config import Config


class BundleSession:
    """
    Remembers what has already been sent to the model for a given file, so
    repeat bundles carry only the delta.

    Imports and dependency skeletons are identical across bundles for the same
    file; re-sending them on every call is ~74% of a typical payload. We track
    them per file and per skeleton-hash, so a body edit (which does not change
    a signature) never triggers a re-send.
    """

    def __init__(self):
        self._imports: Dict[str, str] = {}          # file_key -> hash of sent imports
        self._skeletons: Dict[str, Dict[str, str]] = {}  # file_key -> {marker_id: hash}
        # Staged-but-not-yet-delivered deltas. build_context() computes what to
        # OMIT against the committed state above, and records what it decided to
        # send HERE. Only commit() promotes these to "sent". Without this split
        # the session marked content sent while merely BUILDING the payload, so
        # if that bundle never reached the model (tool error, cancel, retry),
        # the next bundle omitted it as "unchanged, see earlier messages" - a
        # reference to context the model never received (E5).
        self._pending_imports: Dict[str, str] = {}
        self._pending_skeletons: Dict[str, Dict[str, str]] = {}

    @staticmethod
    def _h(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]

    def imports_are_new(self, file_key: str, imports: str) -> bool:
        """Pure query against COMMITTED state; stages the send, never commits."""
        h = self._h(imports)
        if self._imports.get(file_key) == h:
            return False
        self._pending_imports[file_key] = h
        return True

    def new_skeletons(self, file_key: str, blocks: Dict[str, str]) -> Dict[str, str]:
        """Return blocks not already SENT (committed). Stages them; no commit."""
        seen = self._skeletons.get(file_key, {})
        fresh = {}
        staged = self._pending_skeletons.setdefault(file_key, {})
        for m_id, block in blocks.items():
            h = self._h(block)
            if seen.get(m_id) != h:
                staged[m_id] = h
                fresh[m_id] = block
        return fresh

    def commit(self) -> None:
        """Promote staged deltas to sent. Call only AFTER the bundle is
        delivered to the model as a tool result."""
        self._imports.update(self._pending_imports)
        for file_key, marks in self._pending_skeletons.items():
            self._skeletons.setdefault(file_key, {}).update(marks)
        self._pending_imports.clear()
        self._pending_skeletons.clear()

    def rollback(self) -> None:
        """Discard staged deltas (bundle was NOT delivered)."""
        self._pending_imports.clear()
        self._pending_skeletons.clear()

    def reset(self, file_key: Optional[str] = None):
        if file_key is None:
            self._imports.clear()
            self._skeletons.clear()
            self._pending_imports.clear()
            self._pending_skeletons.clear()
        else:
            self._imports.pop(file_key, None)
            self._skeletons.pop(file_key, None)
            self._pending_imports.pop(file_key, None)
            self._pending_skeletons.pop(file_key, None)


class ContextBundler:
    def __init__(self, source: str, language: str, file_key: str = "", session: "BundleSession" = None):
        self.source = source
        self.language = language
        self.source_bytes = source.encode("utf-8")
        self.table = SymbolTable(source, language)
        self.config = Config()
        self.file_key = file_key or "<anon>"
        self.session = session

    def _get_imports(self) -> str:
        """Extracts all top-level import/include statements."""
        # Simple string heuristics are actually fast and safe for this,
        # but since we have AST, let's use it for correctness.
        # Actually, for brevity, we can just grab lines starting with import/from/#include
        imports = []
        for line in self.source.splitlines():
            s_line = line.strip()
            if s_line.startswith("import ") or s_line.startswith("from ") or s_line.startswith("#include"):
                imports.append(line)
            # Add Node.js and CommonJS support
            elif "require(" in s_line or s_line.startswith("export ") or s_line.startswith("module.exports"):
                imports.append(line)
        return "\n".join(imports)
        
    def _find_dependencies(self, node: tree_sitter.Node) -> Set[str]:
        """Finds all dependency identifiers (calls, variables, types) within a node."""
        deps = set()
        
        def walk(n):
            # We want to extract every identifier that might be in our SymbolTable.
            # Instead of manually matching 'call' or 'member_expression' for 90 languages,
            # we just grab ALL identifier-like nodes. The BFS queue safely ignores any
            # identifier that isn't actually indexed in the SymbolTable.
            
            if n.type in ("identifier", "type_identifier", "property_identifier", "field_identifier"):
                deps.add(n.text.decode("utf-8"))
                
            for child in n.children:
                walk(child)
                
        walk(node)
        return deps
        
    def build_context(self, target_marker_ids: List[str] = None, focus_marker: str = None) -> str:
        """
        Builds the context payload for the Main LLM.
        """
        if focus_marker and not target_marker_ids:
            target_marker_ids = [focus_marker]
        elif not target_marker_ids:
            target_marker_ids = []
        output = []
        output.append("=== GLOBAL IMPORTS ===")
        output.append(self._get_imports())
        output.append("")
        
        # We need a quick way to get the skeleton for specific markers
        skel_map = generate_skeleton(self.source, self.language)
        
        processed_targets = set()
        dependencies_found = set()
        dep_depth: Dict[str, int] = {}   # min BFS depth per dep, for relevance ranking
        
        # Resolve targets: accept a 6-hex marker ID, a qualified symbol name
        # ("Thing.update"), or a bare name ("update") when unambiguous.
        resolved = []
        for t in target_marker_ids:
            if t in skel_map:
                resolved.append(t)
                continue
            by_name = self.table.find_by_name(t)
            if by_name:
                resolved.extend(by_name)
                continue
            suffix = [ids for qn, ids in self.table._by_name.items()
                      if qn.rsplit(".", 1)[-1] == t]
            if len(suffix) == 1:
                resolved.extend(suffix[0])
        target_marker_ids = resolved

        # BFS queue for depth-10 recursive dependencies
        queue = [(m_id, 0) for m_id in target_marker_ids if m_id in skel_map]
        
        while queue:
            current_id, depth = queue.pop(0)
            if depth >= 10:
                continue
                
            unit = self.table.get(current_id)
            if not unit:
                continue
                
            if current_id in target_marker_ids:
                processed_targets.add(current_id)
            else:
                dependencies_found.add(current_id)
                dep_depth[current_id] = min(dep_depth.get(current_id, 99), depth)

            if unit.node:
                if "." in unit.qualified_name:
                    parent_name = unit.qualified_name.rsplit(".", 1)[0]
                    parent_ids = self.table.find_by_name(parent_name)
                    for p_id in parent_ids:
                        # the enclosing class / base scaffolding is useful context but must
                        # NOT crowd out the functions the target actually calls: rank deeper.
                        if p_id not in processed_targets and p_id not in dependencies_found:
                            queue.append((p_id, depth + 2))
                            
                deps = self._find_dependencies(unit.node)
                for dep_name in deps:
                    found_ids = self.table.find_by_name(dep_name)
                    if not found_ids:
                        # Blacklist of highly generic methods to prevent context bloat
                        generic_methods = {"get", "set", "update", "delete", "add", "remove", "create", "save", "run", "execute", "init", "start", "stop", "close"}
                        if dep_name not in generic_methods:
                            for known_qual_name, known_ids in self.table._by_name.items():
                                if known_qual_name.endswith(f".{dep_name}"):
                                    found_ids.extend(known_ids)
                    for f_id in found_ids:
                        if f_id not in processed_targets and f_id not in dependencies_found:
                            queue.append((f_id, depth + 1))
                            
        # Rank by relevance: the target's DIRECT calls (shallowest BFS depth) FIRST, then
        # by name for determinism. Alphabetical-only truncation used to evict the methods a
        # function actually calls in favour of alphabetically-earlier scaffolding (the
        # enclosing class, base class, module constants), which tanked recall.
        dep_list = sorted(
            list(dependencies_found),
            key=lambda x: (dep_depth.get(x, 99),
                           self.table.get(x).qualified_name if self.table.get(x) else x))
        max_deps = self.config.max_nested_functions
        
        included_deps = dep_list[:max_deps]
        truncated = len(dep_list) - max_deps
        
        # Prompt Caching Structure: Static context FIRST, variable targets LAST.
        # With a BundleSession, imports and already-sent skeletons are omitted:
        # they are unchanged and remain in the model's message history.
        imports_text = self._get_imports()
        dep_blocks = {d_id: skel_map[d_id] for d_id in included_deps if d_id in skel_map}

        if self.session is not None:
            send_imports = self.session.imports_are_new(self.file_key, imports_text)
            dep_blocks = self.session.new_skeletons(self.file_key, dep_blocks)
        else:
            send_imports = True

        output = []
        if send_imports:
            output.append("=== GLOBAL IMPORTS ===")
            output.append(imports_text)
            output.append("")

        if dep_blocks:
            output.append("=== LOCAL CONTEXT (COMPRESSED MAP) ===")
            for block in dep_blocks.values():
                output.append(block)
                output.append("")
        elif self.session is not None:
            output.append("=== LOCAL CONTEXT: unchanged, see earlier messages ===")
            output.append("")

        if truncated > 0:
            output.append(f"> [!NOTE]")
            output.append(f"> {truncated} other dependent functions were truncated due to depth/context limits.")
            output.append(f"> Use the `expand_context([marker_ids])` tool if you need to see their full bodies.")
            output.append("")
            
        output.append("=== TARGET FUNCTIONS (FULL BODY) ===")
        for m_id in sorted(processed_targets, key=lambda x: self.table.get(x).unit_start_line if self.table.get(x) else 0):
            unit = self.table.get(m_id)
            if unit:
                batch_start = max(1, (unit.unit_start_line - 1) // 50 + 1)
                batch_end = max(1, (unit.unit_end_line - 1) // 50 + 1)
                if batch_start == batch_end:
                    batch_str = f"batch{batch_start}"
                else:
                    batch_str = f"batch{batch_start}-{batch_end}"
                marker_line = f"[{batch_str} | {unit.qualified_name}]\n"
                output.append(marker_line + unit.content_snapshot)
                output.append("-" * 40)
                
        return "\n".join(output)
