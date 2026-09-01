import sys, re, json

with open('d:/Aeve/subagent_flow_20_symbolic.json', 'r', encoding='utf-8') as f:
    text = f.read()
    
# It might have physical newlines inside strings.
# Or it might have unescaped tabs.
text = text.replace('\t', '\\t')
# If there are physical newlines inside quotes, we need to escape them.
# A simpler way: we can just find the JSON array inside the text if it's wrapped in markdown.
if text.startswith('```json'):
    text = text.split('```json')[1].split('```')[0].strip()
elif text.startswith('```'):
    text = text.split('```')[1].split('```')[0].strip()

try:
    data = json.loads(text)
    print("Parsed JSON successfully!")
except json.JSONDecodeError as e:
    print(f"Error parsing JSON: {e}")
    # Let's use ast.literal_eval as a fallback
    import ast
    try:
        # replace true, false, null
        text_ast = text.replace('true', 'True').replace('false', 'False').replace('null', 'None')
        data = ast.literal_eval(text_ast)
        print("Parsed JSON with literal_eval!")
    except Exception as e2:
        print(f"Error with literal_eval: {e2}")
        
if 'data' in locals():
    with open('d:/Aeve/subagent_flow_20_symbolic.json', 'w') as f:
        json.dump(data, f, indent=2)
        print("Wrote fixed JSON!")
