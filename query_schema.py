import sqlite3
conn = sqlite3.connect(r'd:\L2D\.aeve\aeve_memory.db')
c = conn.cursor()
c.execute("SELECT name FROM sqlite_master WHERE type='table'")
print(c.fetchall())
