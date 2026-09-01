import sys, json, asyncio
from thinking.executor import (
    _execute_find_symbol,
    _execute_aeve_read,
    _execute_aeve_flow,
    _execute_aeve_edit
)

async def main():
    if len(sys.argv) < 2:
        sys.exit("Usage: python aeve_bridge.py <payload.json>")
        
    try:
        with open(sys.argv[1], 'r', encoding='utf-8') as f:
            payload = json.load(f)
            
        tool = payload.get("tool")
        args = payload.get("args", {})
        
        if tool == "find_symbol":
            res = await _execute_find_symbol(args)
        elif tool == "aeve_read":
            res = await _execute_aeve_read(args)
        elif tool == "aeve_flow":
            res = await _execute_aeve_flow(args)
        elif tool == "aeve_edit":
            res = await _execute_aeve_edit(args)
        else:
            res = f"Unknown tool: {tool}"
            
        print(res)
    except Exception as e:
        print(f"Bridge Execution Error: {e}")

if __name__ == "__main__":
    asyncio.run(main())
