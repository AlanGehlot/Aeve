import pathlib
content = pathlib.Path(r'D:\L2D\codegen\generator.py').read_text(encoding='utf-8')
old_logic = '''        return self.templates["for_each"].format(
            var=stripped_var, collection=self._gen_expr(stmt.collection), body=body
        )'''
new_logic = '''        return self.templates["for_each"].format(
            var=self._gen_expr(stmt.collection), collection=stripped_var, body=body
        )'''
if old_logic in content:
    content = content.replace(old_logic, new_logic)
    pathlib.Path(r'D:\L2D\codegen\generator.py').write_text(content, encoding='utf-8')
    print("Injected!")
else:
    print("Not found")
