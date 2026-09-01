import re

path = 'd:/Aeve/thinking/web_locator.py'
with open(path, 'r', encoding='utf-8') as f:
    content = f.read()

new_render = '''def render_shortlist(funcs) -> str:
    """Provide function names AND relevant code snippets (signature + hits) 
    so the LLM has actual semantic context to rank with."""
    out = []
    for e in funcs.values():
        try:
            src = open(e["path"], encoding="utf-8", errors="replace").read().splitlines()
        except OSError:
            continue
        
        lo = e["lo"]
        # Grab function signature
        sig = src[lo:lo+3]
        sig_str = "\\n".join(f"  {lo+1+i} | {l}" for i, l in enumerate(sig))
        
        # Grab the lines that actually triggered the search hits
        flagged = sorted(set(e["lines"]))
        snippets = []
        for fl in flagged[:3]:  # Up to 3 snippet areas
            if fl < lo + 3: continue # already in signature
            snip = src[max(0, fl-1):min(len(src), fl+2)]
            lines_str = "\\n".join(f"  {i+1} | {l}" for i, l in zip(range(max(0, fl-1), min(len(src), fl+2)), snip))
            snippets.append("...\\n" + lines_str)
            
        header = f"[{e['rel']}::{e['name']}] (Score: {e['score']:.1f})"
        if snippets:
            out.append(f"{header}\\n{sig_str}\\n" + "\\n".join(snippets))
        else:
            out.append(f"{header}\\n{sig_str}")
            
    return "\\n\\n".join(out)'''

content = re.sub(r'def render_shortlist\(funcs\) -> str:.*?return "\\n"\.join\(f"\{p\}: \{\',\ \'\.join\(sorted\(set\(v\)\)\)\}"\n *for p, v in sorted\(byf\.items\(\)\)\)', new_render, content, flags=re.DOTALL)

with open(path, 'w', encoding='utf-8') as f:
    f.write(content)
print("Replaced render_shortlist")
