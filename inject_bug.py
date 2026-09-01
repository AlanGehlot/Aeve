import pathlib
content = pathlib.Path(r'D:\L2D\parser\tokenizer.py').read_text(encoding='utf-8')
old_comment_logic = '''            # Check for line comment //
            if i + 1 < length and content[i : i + 2] == "//":
                break  # stop processing the rest of this line!'''
new_comment_logic = '''            # Check for line comment //
            if i + 1 < length and content[i : i + 2] == "//":
                i += 2
                continue  # stop processing the rest of this line!'''
content = content.replace(old_comment_logic, new_comment_logic)
pathlib.Path(r'D:\L2D\parser\tokenizer.py').write_text(content, encoding='utf-8')
