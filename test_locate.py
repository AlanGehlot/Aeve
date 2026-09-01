
import asyncio
from thinking.bug_locator import _locate_one, fuzzy_logic_search
import server_state
server_state._WORKSPACE_ROOT = "C:/Users/Shivali Choudhary/Desktop/chess"

async def test():
    root = "C:/Users/Shivali Choudhary/Desktop/chess"
    task = "Pawns move in the wrong direction - they walk backwards toward their own side instead of toward the enemy. At the start of the game a pawn on its starting rank tries to step off the edge of the board behind it (e.g. a white pawn on row 6 tries to advance to row 7 and off the board). The pawn movement direction is reversed."
    
    # run fuzzy search
    cands = fuzzy_logic_search(root, ["pawn", "direction", "move", "board", "white"], ["_pawn_moves", "direction"], [], top_k=8, file_cap=40, query_text=task, rerank=False)
        
    sem = asyncio.Semaphore(6)
    tok = {"calls": 0, "in": 0, "out": 0}
    
    for c in cands:
        if "_pawn_moves" in c["name"]:
            res = await _locate_one(task, c, "gpt-4o", None, sem, tok)
            print("Result for", c["name"], "=>", res)

asyncio.run(test())

