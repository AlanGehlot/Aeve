import sqlite3

db_path = r'C:\Users\Shivali Choudhary\Desktop\chess\.aeve\aeve_memory.db'
conn = sqlite3.connect(db_path)
c = conn.cursor()

c.execute("SELECT role, content FROM conversation_turns WHERE conversation_id='agent_5ca4cc0e' ORDER BY id ASC")
rows = c.fetchall()
if not rows:
    c.execute("SELECT role, content FROM conversation_turns ORDER BY id DESC LIMIT 5;")
    rows = c.fetchall()

for r in rows:
    print(r[0])
    print(r[1][:500])
    print("---")
