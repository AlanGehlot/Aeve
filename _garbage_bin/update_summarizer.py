import re
import pathlib

content = pathlib.Path(r'D:\Aeve\memory\summarizer.py').read_text(encoding='utf-8')

new_prompt = '''_PROMPT = """\\
You are indexing a completed software task so it can be found again later by
semantic search.

Write a summary describing WHAT WAS DONE and WHAT CHANGED - files touched,
functions or symbols involved, decisions taken, problems hit. Someone searching
months later will describe the *code or the problem*, not the sentence the user
originally typed, so write in those terms.

Rules:
- Do not begin with "Task:", "The user", "This task", or any fixed preamble.
- Name concrete things: file names, symbol names, error strings, libraries.
- 2-4 sentences.
- Tags are lowercase keywords someone might search for: components, filenames,
  technologies, error names. Not generic verbs like "create" or "update".
- If the transcript shows the agent reading or heavily relying on specific past memories (e.g. using the fetch_memory tool), extract their integer IDs and include them in the "links" array.

Return ONLY JSON of the form:
{"summary": "...", "tags": ["...", "..."], "links": [12, 42]}

--- TASK AS THE USER PHRASED IT ---
%(task)s

--- WHAT THE AGENT DECIDED ---
%(decision)s

--- WHAT ACTUALLY HAPPENED ---
%(transcript)s
"""'''

content = re.sub(
    r'_PROMPT = """.*?%\(transcript\)s\n"""',
    new_prompt,
    content,
    flags=re.DOTALL
)

content = content.replace(
    'return {"summary": summary, "tags": tags, "generated": False}',
    'return {"summary": summary, "tags": tags, "links": [], "generated": False}'
)

pathlib.Path(r'D:\Aeve\memory\summarizer.py').write_text(content, encoding='utf-8')
print("Updated summarizer.py")
