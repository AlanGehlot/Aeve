import pathlib

content = pathlib.Path(r'D:\Aeve\thinking\output_orchestrator.py').read_text(encoding='utf-8')

# We need to remove the block that appends history.
# Let's find: if history: ... for m in history: ... messages.append(...)
old_block = '''        # history carries the conversation so far, so "add typing to it too"
        # resolves. Unlike research, execution only runs once the user has
        # approved the tradeoff matrix, so history is always populated here.
        if history:
            from thinking.vision import inject_vision
            from thinking.executor import workspace_root
            ws_root = workspace_root()
            
            for m in history:
                if m.get("role") in ("user", "assistant") and m.get("content"):
                    formatted_content = m["content"]
                    if m.get("role") == "user":
                        formatted_content = inject_vision(formatted_content, ws_root)
                    messages.append({"role": m["role"], "content": formatted_content})'''

new_block = '''        # The user's intended architecture: DO NOT send the raw 100k-token history 
        # to the Main LLM! The fast router/query-expander already read it and 
        # condensed it into the expanded prompt/memory_context.
        # Sending history here caused the LLM to completely ignore the FAISS 
        # vector DB and hallucinate context from stale scrollable chat logs!
        pass'''

content = content.replace(old_block, new_block)
pathlib.Path(r'D:\Aeve\thinking\output_orchestrator.py').write_text(content, encoding='utf-8')
print("Patched output_orchestrator.py to stop sending raw history to the LLM!")
