path = 'd:/Aeve/thinking/web_locator.py'
with open(path, 'r', encoding='utf-8') as f:
    content = f.read()

expand_sys = '''_EXPAND_SYS = \"\"\"\\
You are an expert software engineer mapping bug reports to codebase search terms.
The user is reporting a bug in a codebase.
Your job is to generate a list of 1-word code identifiers (variables, concepts, synonyms) \\
that are likely used in the codebase to implement the features mentioned in the bug report.
For example, if the bug mentions 'logging in', you might output ['auth', 'session', 'token', 'login'].
If it mentions 'walking backwards', you might output ['direction', 'move', 'position', 'back', 'reverse'].
Do not include multi-word phrases. Include 10-20 highly relevant terms.

Call the submit_terms tool with an array of these 1-word search terms.\"\"\"
'''

if '_EXPAND_SYS' not in content:
    content = content.replace('_SHORTLIST_SYS = \"\"\"\\', expand_sys + '\n_SHORTLIST_SYS = \"\"\"\\')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(content)
    print('Added _EXPAND_SYS')
