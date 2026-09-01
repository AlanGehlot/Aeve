import os

def append_tool():
    code = """
@register("aeve_prune", parallel_safe=True)
async def _execute_aeve_prune(args: Dict[str, Any]) -> str:
    file_path = args.get("file")
    query = args.get("query")
    if not file_path or not query:
        return "Error: requires 'file' and 'query'"
        
    root = workspace_root()
    loop = asyncio.get_running_loop()
    
    def _prune_sync():
        store = _graph()
        if store is None: return "Graph unavailable."
        
        # In case the agent provides absolute path, make it relative to root
        abs_path = os.path.abspath(file_path)
        try:
            rel = os.path.relpath(abs_path, root)
        except ValueError:
            rel = file_path # If it's already relative or outside
            
        # 1. Get all nodes for this file
        all_rows = store.db.execute(
            "SELECT qname, path, start_line, end_line, signature, kind, doc FROM nodes WHERE path = ?", 
            [rel.replace('\\\\', '/')]
        ).fetchall()
        
        if not all_rows:
            # Try matching basename if absolute path failed
            basename = os.path.basename(rel)
            all_rows = store.db.execute(
                "SELECT qname, path, start_line, end_line, signature, kind, doc FROM nodes WHERE path LIKE ?", 
                ['%' + basename]
            ).fetchall()
            
        if not all_rows:
            return f"No symbols found in {rel}. The file might not be indexed or has no top-level functions."
            
        # 2. Score them
        try:
            from thinking import semantic_index
            import bootstrap, hashlib
            syms = [(r[0], f"{r[0]} {r[6] or ''}") for r in all_rows]
            
            key = hashlib.sha256(root.encode()).hexdigest()[:12]
            cache = str(bootstrap.get_app_dir() / f"semantic_{key}.npz")
            
            names = semantic_index.search(query, syms, cache, limit=3)
            if not names:
                raise ValueError("No semantic matches")
            top_rows = [r for r in all_rows if r[0] in names]
        except Exception:
            # Fallback to simple lexical scanning
            matched = []
            q_lower = query.lower()
            q_parts = q_lower.split()
            for r in all_rows:
                # Rank by number of keyword matches
                score = 0
                text = (r[0] + " " + (r[6] or "")).lower()
                for part in q_parts:
                    if part in text:
                        score += 1
                if score > 0:
                    matched.append((score, r))
            matched.sort(key=lambda x: x[0], reverse=True)
            top_rows = [m[1] for m in matched[:3]]
            
        if not top_rows:
            return f"Pruned {len(all_rows)} symbols in {rel}. None seemed related to '{query}'."
            
        res = [f"--- Pruned to {len(top_rows)} most suspicious symbols out of {len(all_rows)} in {rel} ---"]
        for r in top_rows:
            qname, path, s_line, e_line, sig, kind, doc = r
            body = _read_symbol_body(os.path.join(root, path), s_line, e_line, max_lines=150)
            res.append(f"\\n[{kind}] {qname} (Lines {s_line}-{e_line}):\\n{body}")
            
        return "\\n".join(res)
        
    return await loop.run_in_executor(None, _prune_sync)
"""
    with open("d:/Aeve/thinking/executor.py", "a", encoding="utf-8") as f:
        f.write("\n" + code)
    print("Added aeve_prune tool!")

if __name__ == "__main__":
    append_tool()
