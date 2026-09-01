import pathlib
content = pathlib.Path('core.py').read_text(encoding='utf-8')
content = content.replace('depth = force_task_depth or getattr(self.config, "deliberation", "auto")\n            if depth not in (triage.DIRECT, triage.DELIBERATE):\n                depth = triage.DELIBERATE', 'depth = triage.DIRECT')
pathlib.Path('core.py').write_text(content, encoding='utf-8')
