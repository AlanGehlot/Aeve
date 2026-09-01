import asyncio
import os
from thinking.executor import _execute_find_bug, _TOUCHED_FILES_VAR

async def test():
    args = {
        "actual": "my little guys keep walking backwards instead of towards the enemy. they try to walk off the edge of the board behind them at the start of the battle",
        "engine": "web",
        "fix": True,
        "cwd": "C:/Users/Shivali Choudhary/Desktop/chess",
        "dir": "C:/Users/Shivali Choudhary/Desktop/chess"
    }
    # It might use workspace_root() which relies on server_state
    import server_state
    server_state._WORKSPACE_ROOT = "C:/Users/Shivali Choudhary/Desktop/chess"
    
    _TOUCHED_FILES_VAR.set([])
    res = await _execute_find_bug(args)
    print("--- RESULT ---")
    print(res)

if __name__ == "__main__":
    asyncio.run(test())

