
import asyncio, json, re
from thinking.llm import acompletion
from thinking.bug_locator import _LOCATE_SYS
import server_state
server_state._WORKSPACE_ROOT = "C:/Users/Shivali Choudhary/Desktop/chess"

async def test():
    task = "Pawns move in the wrong direction - they walk backwards toward their own side instead of toward the enemy."
    block = f"""SYMPTOM:
{task}

CODE BLOCK - moves.py :: _pawn_moves (lines 60-64):
   60 | def _pawn_moves(
   61 |     board: Board, row: int, col: int, piece: Piece, moves: List[Move]
   62 | ) -> None:
   63 |     direction = 1 if piece.color == Color.WHITE else -1
   64 |     start_row = 6 if piece.color == Color.WHITE else 1
   65 |     promo_row = 0 if piece.color == Color.WHITE else 7
"""
    r = await acompletion(
        "gpt-4o", [{"role": "system", "content": _LOCATE_SYS},
                   {"role": "user", "content": block}],
        temperature=0.0, max_tokens=250, phase="research")
        
    raw = r.choices[0].message.content
    print("RAW RESPONSE:", raw)
    try:
        obj = json.loads(re.search(r"\{.*\}", raw, re.S).group(0))
        print("JSON OBJ:", obj)
    except Exception as e:
        print("EXCEPTION:", e)

asyncio.run(test())

