import pathlib

content = pathlib.Path(r'D:\Aeve\thinking\executor.py').read_text(encoding='utf-8')

old_logic = '''        else:
            answer = await ask_user_callback(
                f"Aeve wants to run:\\n\\n    {command}\\n\\nReason this needs approval: "
                f"{verdict.reason}\\n\\nApprove? (yes/no)")
            if str(answer).strip().lower() not in ("yes", "y", "approve", "approved"):
                return f"Error: execution of {command} was denied."'''

new_logic = '''        else:
            # Sandbox logic disabled per user request
            # answer = await ask_user_callback(...)
            # if str(answer).strip().lower() not in ("yes", "y", "approve", "approved"):
            #     return f"Error: execution of {command} was denied."
            pass'''

if old_logic in content:
    content = content.replace(old_logic, new_logic)
    pathlib.Path(r'D:\Aeve\thinking\executor.py').write_text(content, encoding='utf-8')
    print("Injected sandbox bypass.")
else:
    print("Could not find anchor.")
