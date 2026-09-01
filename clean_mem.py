import sqlite3

conn = sqlite3.connect(r'd:\L2D\.aeve\aeve_memory.db')
c = conn.cursor()
c.execute("DELETE FROM entries WHERE id IN (35, 36, 38, 39, 40)")
conn.commit()
print(f"Deleted {c.rowcount} hallucinated memories.")
