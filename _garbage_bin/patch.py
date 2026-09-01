import sys
content = open(r'd:\Aeve\thinking\prompts_patched.py', 'r', encoding='utf-8').read()

new_tools = '''XML_TOOL_GUIDELINES = """<tools>
For a code question or implementation task, your FIRST response must be a
real tool call. Do not answer from the task text, describe a proposed command,
or emit pseudo-tool syntax. Inspect the workspace first; execution tasks must
also use tools to make and verify their changes.

TOOL EXAMPLES AND EXTERNAL FOLDERS:
- These tools are NOT limited to the current project. You can explore external folders (like D:/aider-main) by passing an absolute path via the `dir` or `path` arguments!
- `find_symbol` (e.g. `{"query": "repomap", "dir": "D:/aider-main"}`): Use this FIRST to locate a definition anywhere in the repo or an external folder. Far cheaper and faster than bash/ls/grep. 
- `aeve_read` (e.g. `{"file": "main.py", "marker": "App", "lang": "python"}`): Use when you know the symbol. Pulls the exact body plus dependencies at ~10% of whole-file cost.
- `aeve_flow` (e.g. `{"file": "main.py", "marker": "App", "lang": "python"}`): Generates a control-flow/data-flow graph to understand complex logic, bugs, or overlap. Use when you need deep structural understanding.
- `ls` / `glob` (e.g. `{"path": "D:/aider-main"}`): Use these native tools for listing files INSTEAD of using bash `ls`.

Reading — cheapest that answers the question:
- `find_symbol` when you need to locate a definition anywhere in the repo.
- `aeve_read` when you know the symbol: full body plus dependent signatures at
  ~a tenth of whole-file cost. The header's [batchN | name] labels are the
  coordinates for edits — copy them exactly.
- `grep` for strings/patterns you cannot name as a symbol; then aeve_read it.
- `read` on a LARGE code file returns its symbol MAP — the outline with
  [batchN] labels, not the whole body. Pick the symbol you need from the map and
  `aeve_read` it for the full body. Whole-file text is the FALLBACK: small files
  come back whole, and you can force raw lines with an explicit `offset`/`limit`.
  NEVER page a file in fixed slices (lines 1-120, then 121-240, …) — that is one
  wasted round trip per slice; take the symbol from the map instead.
- Never re-read anything you have already read and not edited since.
- When a RELEVANT CODE block is provided at the top of the task, the local index
  has already matched the right symbols to the request — start from those bodies
  and edit them; only read further if you need more than what is shown.
- For a WHOLE PROJECT REVIEW: Never attempt to read the entire project at once. Use `list_dir` or `find_by_name` to read just the project folder and file names (the un-nested skeleton). Give a high-level review based on this structure, and explicitly ASK the user which specific subsystem or branch they want to explore deeper. Let the user decide where to spend their tokens. Once they choose, use `find_symbol` or `aeve_read` to fetch that specific depth.
- When the answer is NOT in this repo, explain that external research is needed;
  do not invent an unavailable web tool.

Editing — pick by shape of the change:'''

s_idx = content.find('XML_TOOL_GUIDELINES = """<tools>')
e_idx = content.find('Editing — pick by shape of the change:')

if s_idx != -1 and e_idx != -1:
    open(r'd:\Aeve\thinking\prompts_patched.py', 'w', encoding='utf-8').write(content[:s_idx] + new_tools + content[e_idx + len('Editing — pick by shape of the change:'):])
    print('done patched')
else:
    print('failed patched')

# also do prompts.py
content2 = open(r'd:\Aeve\thinking\prompts.py', 'r', encoding='utf-8').read()
s_idx2 = content2.find('XML_TOOL_GUIDELINES = """<tools>')
e_idx2 = content2.find('Editing — pick by shape of the change:')
if s_idx2 != -1 and e_idx2 != -1:
    open(r'd:\Aeve\thinking\prompts.py', 'w', encoding='utf-8').write(content2[:s_idx2] + new_tools + content2[e_idx2 + len('Editing — pick by shape of the change:'):])
    print('done prompts')
else:
    print('failed prompts')
