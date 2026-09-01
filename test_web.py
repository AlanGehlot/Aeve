
import asyncio
from thinking.executor import _execute_find_bug
import server_state

async def test():
    server_state._WORKSPACE_ROOT = "C:/Users/Shivali Choudhary/Desktop/chess"
    args = {
        "actual": "Pawns move in the wrong direction - they walk backwards toward their own side instead of toward the enemy. At the start of the game a pawn on its starting rank tries to step off the edge of the board behind it (e.g. a white pawn on row 6 tries to advance to row 7 and off the board). The pawn movement direction is reversed.",
        "engine": "web",
        "fix": True,
        "cwd": "C:/Users/Shivali Choudhary/Desktop/chess",
        "dir": "C:/Users/Shivali Choudhary/Desktop/chess",
        "hints": ["_pawn_moves", "direction", "row", "offset", "Color", "WHITE", "BLACK"]
    }
    res = await _execute_find_bug(args)
    print("--- RESULT ---")
    print(res)

asyncio.run(test())

