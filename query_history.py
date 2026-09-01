import sqlite3
import sys
sys.stdout.reconfigure(encoding='utf-8')
conn = sqlite3.connect(r'd:\L2D\.aeve\aeve_memory.db')
c = conn.cursor()
c.execute("SELECT role, content FROM conversation_turns WHERE conversation_id = '4addd9a1-6d09-4228-8dc8-58646bc31fae' ORDER BY seq DESC LIMIT 10")
rows = c.fetchall()
for role, content in reversed(rows):
    print(f'[{role}]: {content[:300].replace(chr(10), " ")}')
