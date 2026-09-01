import re

with open('d:/Aeve/thinking/web_locator.py', 'r', encoding='utf-8') as f:
    content = f.read()

# 1. Update the prompt to remove the manual JSON instructions
old_prompt = '''Choose only from the list. Reply with JSON only, containing a ranked array of all suspicious functions, best first (minimum 5 items):
{"likely": ["dir/file.py::function", ...]}"""'''

new_prompt = '''Choose only from the list. Call the submit_candidates tool to submit your ranked array of suspicious functions."""'''

content = content.replace(old_prompt, new_prompt)

# 2. Replace _ask function
old_ask = '''async def _ask(model, system, user, timeout, max_tokens=900):
    if litellm is None:
        return None, {}, 0.0
    t0 = time.perf_counter()
    try:
        resp = await asyncio.wait_for(litellm.acompletion(
            model=model,
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": user}],
            max_tokens=max_tokens), timeout=timeout)
    except Exception as ex:                                   # noqa: BLE001
        logger.warning("web_locator: %s call failed (%s)", model, ex)
        return None, {}, time.perf_counter() - t0
    dt = time.perf_counter() - t0
    txt = (resp.choices[0].message.content or "").strip()
    u = getattr(resp, "usage", None)
    tok = {"in": int(getattr(u, "prompt_tokens", 0) or 0),
           "out": int(getattr(u, "completion_tokens", 0) or 0)}
    a, b = txt.find("{"), txt.rfind("}")
    if a < 0 or b < a:
        return None, tok, dt
    try:
        return json.loads(txt[a:b + 1]), tok, dt
    except Exception:                                         # noqa: BLE001
        return None, tok, dt'''

new_ask = '''async def _ask(model, system, user, timeout, max_tokens=900):
    if litellm is None:
        return None, {}, 0.0
        
    tools = [{
        "type": "function",
        "function": {
            "name": "submit_candidates",
            "description": "Submit a ranked array of suspicious functions.",
            "parameters": {
                "type": "object",
                "properties": {
                    "likely": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Ranked array of suspicious functions, best first. You must include at least 5 items if available."
                    }
                },
                "required": ["likely"]
            }
        }
    }]
    
    t0 = time.perf_counter()
    try:
        resp = await asyncio.wait_for(litellm.acompletion(
            model=model,
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": user}],
            tools=tools,
            tool_choice={"type": "function", "function": {"name": "submit_candidates"}},
            max_tokens=max_tokens), timeout=timeout)
    except Exception as ex:
        logger.warning("web_locator: %s call failed (%s)", model, ex)
        return None, {}, time.perf_counter() - t0
        
    dt = time.perf_counter() - t0
    u = getattr(resp, "usage", None)
    tok = {"in": int(getattr(u, "prompt_tokens", 0) or 0),
           "out": int(getattr(u, "completion_tokens", 0) or 0)}
           
    msg = resp.choices[0].message
    if getattr(msg, "tool_calls", None):
        try:
            return json.loads(msg.tool_calls[0].function.arguments), tok, dt
        except Exception:
            pass

    txt = (msg.content or "").strip()
    a, b = txt.find("{"), txt.rfind("}")
    if a < 0 or b < a:
        return None, tok, dt
    try:
        return json.loads(txt[a:b + 1]), tok, dt
    except Exception:
        return None, tok, dt'''

if old_ask in content:
    content = content.replace(old_ask, new_ask)
    with open('d:/Aeve/thinking/web_locator.py', 'w', encoding='utf-8') as f:
        f.write(content)
    print("Success")
else:
    print("Could not find _ask block to replace")
