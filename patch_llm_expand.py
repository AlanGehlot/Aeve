path = 'd:/Aeve/thinking/web_locator.py'
with open(path, 'r', encoding='utf-8') as f:
    content = f.read()

llm_func = '''
async def _llm_expand_query(symptom, model):
    if litellm is None:
        return []
        
    tools = [{
        "type": "function",
        "function": {
            "name": "submit_terms",
            "description": "Submit an array of 1-word search terms.",
            "parameters": {
                "type": "object",
                "properties": {
                    "terms": {
                        "type": "array",
                        "items": {"type": "string"}
                    }
                },
                "required": ["terms"]
            }
        }
    }]
    
    try:
        resp = await asyncio.wait_for(litellm.acompletion(
            model=model,
            messages=[{"role": "system", "content": _EXPAND_SYS},
                      {"role": "user", "content": f"SYMPTOM:\n{symptom}"}],
            tools=tools,
            tool_choice={"type": "function", "function": {"name": "submit_terms"}},
            max_tokens=200), timeout=30.0)
            
        msg = resp.choices[0].message
        if getattr(msg, "tool_calls", None):
            import json
            args = json.loads(msg.tool_calls[0].function.arguments)
            return args.get("terms", [])
    except Exception as ex:
        logger.warning("web_locator: LLM expansion failed (%s)", ex)
    return []
'''

if '_llm_expand_query' not in content:
    content = content.replace('async def _shortlist', llm_func.strip() + '\n\n\nasync def _shortlist')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(content)
    print('Added _llm_expand_query')
