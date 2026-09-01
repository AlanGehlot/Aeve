import sqlite3
db_path = r'C:\Users\Shivali Choudhary\.aeve\graph_96ea17060f4b.db'
c = sqlite3.connect(db_path).cursor()

c.execute("SELECT count(*) FROM nodes WHERE kind IN ('class', 'function') AND path NOT LIKE '%tests%'")
print('Total without tests:', c.fetchone()[0])

c.execute("SELECT path, kind, qname FROM nodes WHERE kind IN ('class', 'function') AND path NOT LIKE '%tests%'")
rows = c.fetchall()
skeleton = []
curr = ''
for p, k, q in sorted(rows, key=lambda x: (x[0], x[2])):
    if p != curr:
        skeleton.append(f'\n--- {p} ---')
        curr = p
    skeleton.append(f'[{k}] {q}')

text = '\n'.join(skeleton)
print(f'Skeleton length without tests: {len(text)} chars (~{len(text)//4} tokens)')
