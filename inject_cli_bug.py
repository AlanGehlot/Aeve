import pathlib

content = pathlib.Path(r'D:\L2D\cli\main.py').read_text(encoding='utf-8')

old_logic = '''        choice = input("\\nDo you want to proceed with code generation? (y/n): ").strip().lower()
        if choice != 'y':
            print("Compilation aborted by user. Please fix the warnings and try again.")'''

new_logic = '''        choice = input("\\nDo you want to proceed with code generation? (y/n): ").strip().lower()
        if choice == 'y':
            print("Compilation aborted by user. Please fix the warnings and try again.")'''

if old_logic in content:
    content = content.replace(old_logic, new_logic)
    pathlib.Path(r'D:\L2D\cli\main.py').write_text(content, encoding='utf-8')
    print("Injected inverted boolean bug.")
else:
    print("Could not find anchor.")
