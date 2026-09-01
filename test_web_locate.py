
import asyncio
from thinking.web_locator import locate
import server_state
server_state._WORKSPACE_ROOT = "C:/Users/Shivali Choudhary/Desktop/chess"

async def test():
    root = "C:/Users/Shivali Choudhary/Desktop/chess"
    task = "Pawns move in the wrong direction."
    res = await locate(root, task, "gpt-4o", extra_terms=["pawn", "direction"])
    print("RES:", res)

asyncio.run(test())

