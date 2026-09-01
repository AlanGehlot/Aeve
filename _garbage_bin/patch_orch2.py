import pathlib

content = pathlib.Path(r'D:\Aeve\thinking\orchestrator.py').read_text(encoding='utf-8')

old_block = '''            if history:
                try:
                    from thinking.vision import inject_vision
                    from thinking.executor import workspace_root
                    ws_root = workspace_root()
                except Exception:
                    inject_vision = None
                    ws_root = None

                for m in history:
                    if m.get("role") in ("user", "assistant") and m.get("content"):
                        formatted_content = m["content"]
                        if m.get("role") == "user" and inject_vision and ws_root:
                            formatted_content = inject_vision(formatted_content, ws_root)
                        messages.append({"role": m["role"], "content": formatted_content})'''

new_block = '''            # The user's intended architecture: DO NOT send the raw history 
            # to the Main LLM. Rely on the Expanded Prompt + Memory Context instead.
            pass'''

content = content.replace(old_block, new_block)
pathlib.Path(r'D:\Aeve\thinking\orchestrator.py').write_text(content, encoding='utf-8')
print("Patched orchestrator.py to stop sending raw history!")
