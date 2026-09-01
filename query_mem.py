import sqlite3
import json

conn = sqlite3.connect(r'd:\L2D\.aeve\aeve_memory.db')
c = conn.cursor()
c.execute("SELECT id, summary, tags FROM entries WHERE summary LIKE '%queen%' OR tags LIKE '%queen%'")
rows = c.fetchall()
for r in rows:
    print(f'ID {r[0]}:\nSUMMARY: {r[1]}\nTAGS: {r[2]}\n')
