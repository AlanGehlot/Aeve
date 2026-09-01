import sys
import os

def patch():
    file_path = "d:/Aeve/thinking/executor.py"
    with open(file_path, "r", encoding="utf-8") as f:
        content = f.read()
        
    new_func = '''
@register("find_symbol", parallel_safe=True)
async def _execute_find_symbol(args: Dict[str, Any]) -> str:
    queries = args.get("queries")
    if not queries:
        q = args.get("query")
        queries = [q] if q else []
        
    queries = [str(q).strip() for q in queries if str(q).strip()]
    if not queries:
        return "Error: find_symbol requires 'query' (string) or 'queries' (list)."
        
    kind = args.get("kind")
    try:
        limit = max(1, min(int(args.get("limit") or 20), 50))
    except (TypeError, ValueError):
        limit = 20

    root = workspace_root()
    loop = asyncio.get_running_loop()
    
    # 1. Force sequential graph initialization to avoid SQLite lock contention
    store = await loop.run_in_executor(None, _graph)
    if store is None:
        return "Symbol index unavailable for this project. Use grep to locate the symbol instead."

    # 2. Run all queries concurrently (graph is now cached)
    async def process_one(query: str) -> str:
        if _dedup(_SEEN_SEARCHES_VAR, ("find_symbol", query, kind, limit)):
            return f"--- Query: {query} ---\\n(You already looked up '{query}' earlier in this task. Reuse the matches.)"

        tasks = [loop.run_in_executor(None, _find_symbol_sync, query, kind, limit, root)]
        if _sem_enabled():
            tasks.append(loop.run_in_executor(None, _semantic_symbol_sync, query, kind, limit, root))
        done = await asyncio.gather(*tasks, return_exceptions=True)

        lex = done[0] if not isinstance(done[0], BaseException) else None
        sem = done[1] if len(done) > 1 and not isinstance(done[1], BaseException) else []

        if lex is None and not sem:
            return f"--- Query: {query} ---\\nSymbol index unavailable for this query."

        merged, seen = [], set()
        for r in (lex or []):
            if r[0] not in seen:
                seen.add(r[0]); merged.append((r, "name"))
        for r in (sem or []):
            if r[0] not in seen:
                seen.add(r[0]); merged.append((r, "meaning"))

        if not merged:
            return f"--- Query: {query} ---\\nNo symbol matches '{query}'. Try a shorter name, or use grep."

        rows = []
        for (qname, path, s_line, e_line, b_start, b_end, sig, symkind), match_type in merged:
            rel = os.path.relpath(path, root)
            rows.append(f"  [{match_type:<7}] {qname}  ({symkind})\\n      {rel}:{s_line}-{e_line}\\n      `{sig}`")

        return f"--- Query: {query} ---\\n" + "\\n".join(rows)

    task_coros = [process_one(q) for q in queries]
    results = await asyncio.gather(*task_coros)
    
    return "\\n\\n".join(results)
'''

    if "_execute_find_symbol" not in content:
        with open(file_path, "a", encoding="utf-8") as f:
            f.write(new_func)
        print("Patched executor.py successfully (appended _execute_find_symbol).")
    else:
        print("Already patched.")

if __name__ == "__main__":
    patch()
