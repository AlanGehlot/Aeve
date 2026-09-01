with open('sessions.py', 'r', encoding='utf-8') as f:
    lines = f.read().splitlines()

mangled = [
    "        if not url:",
    "            prepared_request = Request()",
    "            resp.history = []",
    "            hist.append(resp)",
    "            try:",
    "                resp.content",
    "            except ValueError:",
    "                resp.read(True)",
    "            if resp.history == 0:",
    "                raise ConnectionError(",
    "                    f'Exceeded {self.max_redirects} redirects.', response=resp",
    "                )"
]

lines[203:219] = mangled

with open('sessions_nightmare.py', 'w', encoding='utf-8') as f:
    f.write('\n'.join(lines))
