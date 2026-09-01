import sqlite3

db_path = r'C:\Users\Shivali Choudhary\.aeve\graph_96ea17060f4b.db'
conn = sqlite3.connect(db_path)
c = conn.cursor()

c.execute("SELECT name FROM sqlite_master WHERE type='table';")
tables = c.fetchall()
print("Tables:", tables)

for table in tables:
    c.execute(f"PRAGMA table_info({table[0]})")
    print(f"\nSchema for {table[0]}:")
    for col in c.fetchall():
        print("  ", col)
