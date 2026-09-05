import sys
import json
import asyncio
from thinking.executor import _execute_aeve_flow

async def main():
    if len(sys.argv) < 2:
        print("Usage: python aeve_flow_cli.py <path_to_args.json>")
        sys.exit(1)
        
    try:
        with open(sys.argv[1], 'r', encoding='utf-8') as f:
            args = json.load(f)
            
        result = await _execute_aeve_flow(args)
        print(result)
        
    except Exception as e:
        print(f"Bridge Execution Error: {e}")

if __name__ == "__main__":
    asyncio.run(main())
