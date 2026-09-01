import sqlite3
import json

db_path = r'C:\Users\Shivali Choudhary\Desktop\chess\.aeve\aeve_memory.db'
try:
    conn = sqlite3.connect(db_path)
    c = conn.cursor()
    c.execute("SELECT role, content FROM conversation_turns WHERE conversation_id='agent_5ca4cc0e' ORDER BY id ASC")
    rows = c.fetchall()
    print("Found", len(rows), "rows for agent_5ca4cc0e")
    for r in rows:
        print(r[0])
        print(str(r[1])[:500])
        print("---")
except Exception as e:
    print(e)
