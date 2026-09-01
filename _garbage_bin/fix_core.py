import pathlib, re
content = pathlib.Path('core.py').read_text(encoding='utf-8')
pattern = r'# Bypass Triage UI Phase and force TASK mode.*?else f\" \(classified by \{router_model\}\)\)\)'
replacement = '''            # Bypass Triage UI Phase and force TASK mode
            mode = triage.TASK
            depth = force_task_depth or getattr(self.config, \"deliberation\", \"auto\")
            if depth not in (triage.DIRECT, triage.DELIBERATE):
                depth = triage.DELIBERATE'''
content = re.sub(pattern, replacement, content, flags=re.DOTALL)
pathlib.Path('core.py').write_text(content, encoding='utf-8')
