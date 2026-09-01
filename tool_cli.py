import sys
import json
import asyncio
from thinking.executor import execute_tool

async def main():
    if len(sys.argv) < 2:
        print("Usage: python tool_cli.py '<json_tool_payload>'")
        sys.exit(1)
        
    try:
        payload = json.loads(sys.argv[1])
        tool_name = payload.get("name")
        args = payload.get("args", {})
        
        if not tool_name:
            print("Error: JSON must contain 'name' field.")
            sys.exit(1)
            
        result = await execute_tool(tool_name, args)
        print(result)
    except json.JSONDecodeError:
        print("Error: Invalid JSON payload.")
        sys.exit(1)
    except Exception as e:
        print(f"Error: {e}")
        sys.exit(1)

if __name__ == "__main__":
    asyncio.run(main())
